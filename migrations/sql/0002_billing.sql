-- Bills: the legal paper, and its numbers. A bill never changes; a new one replaces it.
create schema billing;
grant usage on schema billing to kosh_app;

-- Each till has its own letter and its own row of numbers in each financial year. Without a device it is the server's: S.
create table billing.number_series (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  device_id uuid,
  letter text not null check (letter ~ '^[A-Z]{1,2}$'),
  kind text not null check (kind in ('bill', 'credit-note')),
  -- Such as "26-27".
  financial_year text not null check (financial_year ~ '^[0-9]{2}-[0-9]{2}$'),
  last_number integer not null default 0 check (last_number >= 0),
  unique (restaurant_id, id),
  unique (outlet_id, letter, kind, financial_year),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, device_id) references identity.devices (restaurant_id, id)
);
call core.wall_in('billing.number_series', 'select, insert, update');

-- Every number that was given. One that is given back leaves this list, and the next bill gets it.
create table billing.bill_numbers (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  series_id uuid not null,
  order_id uuid not null,
  number integer not null check (number > 0),
  -- "KP/26-27/A2412" on paper, "A2412" on the screens. GST law allows 16 characters.
  text text not null check (length(text) <= 16),
  short text not null,
  state text not null default 'given' check (state in ('given', 'used', 'cancelled')),
  given_at timestamptz not null default now(),
  ended_at timestamptz,
  reason text,
  -- Of a printed bill that was cancelled or replaced.
  old_total bigint,
  new_total bigint,
  approval_id uuid,
  unique (restaurant_id, id),
  unique (series_id, number),
  unique (restaurant_id, text),
  foreign key (restaurant_id, series_id) references billing.number_series (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id),
  foreign key (restaurant_id, approval_id) references identity.approvals (restaurant_id, id)
);
create index on billing.bill_numbers (order_id);
create unique index one_number_each on billing.bill_numbers (order_id) where state <> 'cancelled';
call core.wall_in('billing.bill_numbers');

create table billing.bills (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  order_id uuid not null,
  number_id uuid not null unique,
  state text not null check (state in ('printed', 'paid', 'on-account', 'unpaid', 'replaced', 'cancelled')),
  -- When it was printed first, or paid without printing. The date is the one in the outlet's time zone, for GST.
  issued_at timestamptz not null default now(),
  issued_on date not null,
  -- The day of the sale: null until it is paid, on account or unpaid.
  business_day date,
  finished_at timestamptz,
  finished_by uuid,
  finish_reason text,
  approval_id uuid,
  printed_at timestamptz,
  copies integer not null default 0,
  title text not null check (title in ('Tax invoice', 'Bill of supply')),
  -- Copies, because the restaurant may move or change its name.
  seller_name text not null,
  seller_legal_name text not null,
  seller_address text not null,
  seller_phone text not null default '',
  seller_gstin text not null default '',
  seller_fssai text not null default '',
  buyer_gstin text not null default '',
  buyer_name text not null default '',
  buyer_address text not null default '',
  place_of_supply text not null default '',
  kind text not null,
  -- "Table 7", "Takeaway 63"
  place text not null,
  guests integer not null default 0,
  served_by text not null default '',
  customer_id uuid,
  subtotal bigint not null,
  discount bigint not null,
  points bigint not null,
  service_charge bigint not null,
  online_charge bigint not null,
  taxable bigint not null,
  cgst bigint not null,
  sgst bigint not null,
  round_off bigint not null,
  total bigint not null check (total >= 0),
  unique (restaurant_id, id),
  check (taxable = subtotal - discount - points + service_charge + online_charge),
  check (total = taxable + cgst + sgst + round_off),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id),
  foreign key (restaurant_id, number_id) references billing.bill_numbers (restaurant_id, id),
  foreign key (restaurant_id, customer_id) references customers.customers (restaurant_id, id),
  foreign key (restaurant_id, approval_id) references identity.approvals (restaurant_id, id)
);
create index on billing.bills (order_id);
create index on billing.bills (restaurant_id, outlet_id, business_day);
create index on billing.bills (restaurant_id, outlet_id, issued_on);
call core.wall_in('billing.bills', 'select, insert, update');

-- Printing, paying and replacing move a bill on. What it says stays.
create function billing.keep_bill() returns trigger language plpgsql as $$
declare
  moves text[] := '{state,business_day,finished_at,finished_by,finish_reason,approval_id,printed_at,copies}';
begin
  if to_jsonb(new) - moves <> to_jsonb(old) - moves then
    raise exception 'A bill never changes';
  end if;
  if old.state <> 'printed' and new.state <> old.state then
    raise exception 'This bill is final';
  end if;
  return new;
end $$;
create trigger keeps_its_content before update on billing.bills for each row execute function billing.keep_bill();

create table billing.bill_lines (
  bill_id uuid not null,
  restaurant_id uuid not null,
  position integer not null,
  dish_id uuid not null,
  code integer not null,
  name text not null,
  name_hindi text not null default '',
  details text not null default '',
  quantity integer not null,
  unit_price bigint not null,
  amount bigint not null,
  gst_rate integer not null,
  hsn text not null default '',
  primary key (bill_id, position),
  foreign key (restaurant_id, bill_id) references billing.bills (restaurant_id, id),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id)
);
call core.wall_in('billing.bill_lines', 'select, insert');
create trigger never_changes before update or delete on billing.bill_lines for each row execute function core.refuse_change();

create table billing.bill_taxes (
  bill_id uuid not null,
  restaurant_id uuid not null,
  kind text not null check (kind in ('cgst', 'sgst', 'igst', 'vat', 'cess')),
  -- Hundredths of a percent.
  rate integer not null,
  taxable bigint not null,
  amount bigint not null,
  primary key (bill_id, kind, rate),
  foreign key (restaurant_id, bill_id) references billing.bills (restaurant_id, id)
);
call core.wall_in('billing.bill_taxes', 'select, insert');
create trigger never_changes before update or delete on billing.bill_taxes for each row execute function core.refuse_change();

-- Everything that was taken off or added, with who did it.
create table billing.bill_adjustments (
  bill_id uuid not null,
  restaurant_id uuid not null,
  kind text not null check (kind in ('discount', 'points', 'service-charge', 'online-charge')),
  amount bigint not null,
  reason text not null default '',
  person_id uuid,
  approval_id uuid,
  primary key (bill_id, kind),
  foreign key (restaurant_id, bill_id) references billing.bills (restaurant_id, id),
  foreign key (restaurant_id, approval_id) references identity.approvals (restaurant_id, id)
);
call core.wall_in('billing.bill_adjustments', 'select, insert');
create trigger never_changes before update or delete on billing.bill_adjustments for each row execute function core.refuse_change();

-- Who plans to pay what. A part goes away once its money is there.
create table billing.bill_parts (
  id uuid primary key,
  restaurant_id uuid not null,
  order_id uuid not null,
  position integer not null,
  from_name text,
  mode text not null check (mode in ('upi', 'cash', 'card')),
  amount bigint not null check (amount > 0),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id)
);
create index on billing.bill_parts (order_id);
call core.wall_in('billing.bill_parts');

-- The orders that take the place of a printed bill. A split makes several, a merge makes one out of two.
create table billing.bill_replacements (
  restaurant_id uuid not null,
  old_bill_id uuid not null,
  order_id uuid not null,
  new_bill_id uuid,
  primary key (old_bill_id, order_id),
  foreign key (restaurant_id, old_bill_id) references billing.bills (restaurant_id, id),
  foreign key (restaurant_id, order_id) references orders.orders (restaurant_id, id),
  foreign key (restaurant_id, new_bill_id) references billing.bills (restaurant_id, id)
);
create index on billing.bill_replacements (order_id);
call core.wall_in('billing.bill_replacements');
