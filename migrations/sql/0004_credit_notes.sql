-- A bill never changes. Money that is given back, or a bill that was a mistake, gets a credit note with a number of its own.
create table billing.credit_notes (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  bill_id uuid not null,
  kind text not null check (kind in ('refund', 'void')),
  series_id uuid not null,
  number integer not null check (number > 0),
  -- "KP/26-27/CN12" on paper, "CN12" on the screens.
  text text not null check (length(text) <= 16),
  short text not null,
  issued_at timestamptz not null default now(),
  issued_on date not null,
  -- It lowers the sales of this day, not of the day of the bill, so a closed day stays as it was.
  business_day date not null,
  reason text not null check (length(reason) between 1 and 200),
  person_id uuid not null,
  approval_id uuid,
  taxable bigint not null check (taxable >= 0),
  cgst bigint not null check (cgst >= 0),
  sgst bigint not null check (sgst >= 0),
  round_off bigint not null,
  total bigint not null check (total >= 0),
  unique (restaurant_id, id),
  unique (series_id, number),
  unique (restaurant_id, text),
  check (total = taxable + cgst + sgst + round_off),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, bill_id) references billing.bills (restaurant_id, id),
  foreign key (restaurant_id, series_id) references billing.number_series (restaurant_id, id),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id),
  foreign key (restaurant_id, approval_id) references identity.approvals (restaurant_id, id)
);
create index on billing.credit_notes (bill_id);
create index on billing.credit_notes (restaurant_id, outlet_id, business_day);
create index on billing.credit_notes (restaurant_id, outlet_id, issued_on);
create unique index one_void_each on billing.credit_notes (bill_id) where kind = 'void';
call core.wall_in('billing.credit_notes', 'select, insert');
create trigger never_changes before update or delete on billing.credit_notes for each row execute function core.refuse_change();

-- The dishes that were given back. None if someone typed an amount.
create table billing.credit_note_lines (
  credit_note_id uuid not null,
  restaurant_id uuid not null,
  bill_id uuid not null,
  position integer not null,
  -- Thousandths, like on the bill.
  quantity integer not null check (quantity > 0),
  primary key (credit_note_id, position),
  foreign key (restaurant_id, credit_note_id) references billing.credit_notes (restaurant_id, id),
  foreign key (bill_id, position) references billing.bill_lines (bill_id, position)
);
create index on billing.credit_note_lines (bill_id);
call core.wall_in('billing.credit_note_lines', 'select, insert');
create trigger never_changes before update or delete on billing.credit_note_lines for each row execute function core.refuse_change();

create table billing.credit_note_taxes (
  credit_note_id uuid not null,
  restaurant_id uuid not null,
  kind text not null check (kind in ('cgst', 'sgst', 'igst', 'vat', 'cess')),
  rate integer not null,
  taxable bigint not null,
  amount bigint not null,
  primary key (credit_note_id, kind, rate),
  foreign key (restaurant_id, credit_note_id) references billing.credit_notes (restaurant_id, id)
);
call core.wall_in('billing.credit_note_taxes', 'select, insert');
create trigger never_changes before update or delete on billing.credit_note_taxes for each row execute function core.refuse_change();

-- However many people press at once, a bill never gives back more than its total.
create function billing.keep_within_bill() returns trigger language plpgsql as $$
declare
  total bigint;
begin
  select b.total into total from billing.bills b where b.id = new.bill_id for update;
  if new.total + coalesce((select sum(c.total) from billing.credit_notes c where c.bill_id = new.bill_id), 0) > total then
    raise exception 'More would be given back than the bill was';
  end if;
  return new;
end $$;
create trigger stays_within_bill before insert on billing.credit_notes for each row execute function billing.keep_within_bill();

-- Every sales figure adds up these lines: a bill adds to its day, a credit note takes away from the day it was made.
create view billing.sales_entries with (security_invoker = true) as
  select b.restaurant_id, b.outlet_id, b.business_day as day, b.finished_at as at, 'sale' as kind, b.id as bill_id,
    null::uuid as credit_note_id, b.taxable, b.cgst, b.sgst, b.round_off, b.total, b.discount + b.points as discounts
  from billing.bills b where b.state in ('paid', 'on-account', 'unpaid')
  union all
  select c.restaurant_id, c.outlet_id, c.business_day, c.issued_at, c.kind, c.bill_id,
    c.id, -c.taxable, -c.cgst, -c.sgst, -c.round_off, -c.total, case when c.kind = 'void' then -(b.discount + b.points) else 0 end
  from billing.credit_notes c join billing.bills b on b.id = c.bill_id;
grant select on billing.sales_entries to kosh_app;

create index on billing.bills (customer_id) where customer_id is not null;

-- When the server got it. A till without internet sends its bills later, maybe after the day was closed.
alter table billing.bills add saved_at timestamptz;
alter table billing.bills disable trigger keeps_its_content;
update billing.bills set saved_at = issued_at;
alter table billing.bills enable trigger keeps_its_content;
alter table billing.bills alter saved_at set default now(), alter saved_at set not null;

-- A company's GSTIN that was wrong on the bill. The bill itself stays; the GST files use the right one.
create table billing.gstin_corrections (
  bill_id uuid primary key,
  restaurant_id uuid not null,
  gstin text not null check (gstin ~ '^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'),
  person_id uuid not null,
  at timestamptz not null default now(),
  foreign key (restaurant_id, bill_id) references billing.bills (restaurant_id, id),
  foreign key (restaurant_id, person_id) references identity.people (restaurant_id, id)
);
call core.wall_in('billing.gstin_corrections', 'select, insert, update');

-- How the money of a credit note goes back. "by-hand" means that a person gives it: from the till, or in their own bank app.
alter table payments.refunds
  add credit_note_id uuid,
  add method text not null default 'upi' check (method in ('upi', 'cash', 'card', 'online', 'later')),
  add provider text not null default 'razorpay' check (provider in ('by-hand', 'simulated', 'razorpay')),
  -- The till that the cash came from.
  add drawer_id uuid,
  add foreign key (restaurant_id, credit_note_id) references billing.credit_notes (restaurant_id, id),
  add foreign key (restaurant_id, drawer_id) references identity.devices (restaurant_id, id);
update payments.refunds r set method = p.method, provider = p.provider from payments.payments p where p.id = r.payment_id;
alter table payments.refunds
  alter method drop default,
  alter provider drop default,
  add check ((method = 'cash') = (drawer_id is not null)),
  add check (method not in ('cash', 'later') or provider = 'by-hand');
create index on payments.refunds (credit_note_id) where credit_note_id is not null;

-- Refunds by hand never wait for a payment company.
create or replace function payments.open_refunds() returns table (id uuid, restaurant_id uuid)
language sql stable security definer set search_path = '' as $$
  select r.id, r.restaurant_id from payments.refunds r
  where r.state in ('waiting', 'accepted') and r.provider <> 'by-hand'
    and coalesce(r.asked_provider_at, r.created_at) <= now() - case r.state when 'waiting' then interval '1 minute' else interval '30 minutes' end
  order by r.created_at limit 50
$$;

-- Points come back when a bill is refunded, which may happen more than once.
drop index customers.points_once;
create unique index points_once on customers.points_entries (order_id, kind) where order_id is not null and kind <> 'correction';
