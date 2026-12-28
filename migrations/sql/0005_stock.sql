-- What is in the store, what dishes are made of, and who it is bought from.
-- Quantities are thousandths of a unit: 250 is 250 g, 1000 is one egg.
create schema stock;
grant usage on schema stock to kosh_app;

create table stock.suppliers (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null check (length(name) between 1 and 60),
  sells text not null default '' check (length(sells) <= 80),
  mobile text not null check (mobile ~ '^[6-9][0-9]{9}$'),
  -- Paid so many days after each delivery.
  pays_after integer not null check (pays_after between 0 and 365),
  created_at timestamptz not null default now(),
  unique (restaurant_id, id)
);
create unique index one_supplier_name_each on stock.suppliers (restaurant_id, lower(name));
call core.wall_in('stock.suppliers', 'select, insert, update');

-- An item is the same in every outlet, so one recipe is enough. How much there is belongs to the outlet.
create table stock.items (
  id uuid primary key,
  restaurant_id uuid not null references restaurants.restaurants,
  name text not null check (length(name) between 1 and 60),
  unit text not null check (unit in ('kg', 'litre', 'pieces')),
  kind text not null check (length(kind) between 1 and 40),
  unique (restaurant_id, id)
);
create unique index one_item_name_each on stock.items (restaurant_id, lower(name));
call core.wall_in('stock.items', 'select, insert, update');

create table stock.outlet_items (
  restaurant_id uuid not null,
  outlet_id uuid not null,
  item_id uuid not null,
  place text not null check (length(place) between 1 and 40),
  supplier_id uuid,
  -- For one unit.
  price bigint not null check (price >= 0),
  price_before bigint not null check (price_before >= 0),
  -- The sum of its entries. Below zero, more was used than anybody wrote down.
  quantity bigint not null default 0,
  primary key (outlet_id, item_id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, item_id) references stock.items (restaurant_id, id),
  foreign key (restaurant_id, supplier_id) references stock.suppliers (restaurant_id, id)
);
call core.wall_in('stock.outlet_items', 'select, insert, update');

-- Everything that went in or out.
create table stock.entries (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  -- Empty for spices and oil, which only have a cost.
  item_id uuid,
  kind text not null check (kind in ('opening', 'delivery', 'use', 'cancelled', 'waste', 'count', 'adjust', 'below-zero')),
  quantity bigint not null,
  left_after bigint not null default 0,
  -- What it was worth on that day. What went out counts as food cost.
  cost bigint not null default 0 check (cost >= 0),
  reason text not null default '' check (length(reason) <= 80),
  -- The bill, the cancelled dish or the purchase order that it comes from. It counts once.
  source_id uuid,
  business_day date not null,
  person_id uuid,
  at timestamptz not null default now(),
  check (item_id is not null or (kind in ('use', 'cancelled') and quantity = 0)),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, item_id) references stock.items (restaurant_id, id)
);
create unique index once_for_each_source on stock.entries (source_id, item_id) nulls not distinct where source_id is not null and kind <> 'below-zero';
create index on stock.entries (outlet_id, item_id, business_day);
create index on stock.entries (restaurant_id, outlet_id, business_day);
call core.wall_in('stock.entries', 'select, insert');
create trigger never_changes before update or delete on stock.entries for each row execute function core.refuse_change();

-- A count that is not finished. Afterwards it is in the entries.
create table stock.count_lines (
  restaurant_id uuid not null,
  outlet_id uuid not null,
  item_id uuid not null,
  counted bigint check (counted >= 0),
  reason text not null default '' check (length(reason) <= 60),
  primary key (outlet_id, item_id),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, item_id) references stock.items (restaurant_id, id)
);
call core.wall_in('stock.count_lines');

-- What goes into one plate. Sales from before the recipe say nothing about food cost.
create table stock.recipes (
  dish_id uuid primary key,
  restaurant_id uuid not null,
  created_at timestamptz not null default now(),
  unique (restaurant_id, dish_id),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id)
);
call core.wall_in('stock.recipes');

create table stock.recipe_lines (
  restaurant_id uuid not null,
  dish_id uuid not null,
  position integer not null,
  item_id uuid,
  quantity bigint not null default 0 check (quantity >= 0),
  -- For spices and oil. Everything else costs what the item costs.
  cost bigint not null default 0 check (cost >= 0),
  primary key (dish_id, position),
  check ((item_id is null) = (quantity = 0)),
  foreign key (restaurant_id, dish_id) references stock.recipes (restaurant_id, dish_id) on delete cascade,
  foreign key (restaurant_id, item_id) references stock.items (restaurant_id, id)
);
create index on stock.recipe_lines (item_id);
call core.wall_in('stock.recipe_lines');

create table stock.purchase_orders (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  number integer not null check (number > 0),
  supplier_id uuid not null,
  status text not null check (status in ('draft', 'sent', 'confirmed', 'received', 'cancelled')),
  deliver_by date not null,
  person_id uuid,
  created_at timestamptz not null default now(),
  sent_at timestamptz,
  received_at timestamptz,
  received_on date,
  bill_number text not null default '' check (length(bill_number) <= 40),
  paid_how text check (paid_how in ('later', 'cash', 'upi', 'bank')),
  note text not null default '' check (length(note) <= 300),
  photo_id uuid,
  unique (restaurant_id, id),
  unique (restaurant_id, number),
  check ((status = 'received') = (received_at is not null)),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, supplier_id) references stock.suppliers (restaurant_id, id),
  foreign key (restaurant_id, photo_id) references core.files (restaurant_id, id)
);
create index on stock.purchase_orders (outlet_id, status);
call core.wall_in('stock.purchase_orders');

create table stock.purchase_order_lines (
  restaurant_id uuid not null,
  order_id uuid not null,
  position integer not null,
  item_id uuid not null,
  quantity bigint not null check (quantity > 0),
  price bigint not null check (price >= 0),
  -- What arrived, and the price on the supplier's bill.
  received bigint check (received >= 0),
  billed_price bigint check (billed_price >= 0),
  primary key (order_id, item_id),
  foreign key (restaurant_id, order_id) references stock.purchase_orders (restaurant_id, id) on delete cascade,
  foreign key (restaurant_id, item_id) references stock.items (restaurant_id, id)
);
call core.wall_in('stock.purchase_order_lines');

-- What the restaurant owes its suppliers: deliveries add to it, payments take away.
create table stock.supplier_entries (
  id uuid primary key,
  restaurant_id uuid not null,
  outlet_id uuid not null,
  supplier_id uuid not null,
  kind text not null check (kind in ('delivery', 'payment')),
  amount bigint not null check (amount > 0),
  order_id uuid,
  pay_by date,
  paid_how text check (paid_how in ('cash', 'till', 'upi', 'bank')),
  reference text not null default '' check (length(reference) <= 60),
  business_day date not null,
  person_id uuid,
  at timestamptz not null default now(),
  check ((kind = 'delivery') = (pay_by is not null)),
  check ((kind = 'payment') = (paid_how is not null)),
  foreign key (restaurant_id, outlet_id) references restaurants.outlets (restaurant_id, id),
  foreign key (restaurant_id, supplier_id) references stock.suppliers (restaurant_id, id),
  foreign key (restaurant_id, order_id) references stock.purchase_orders (restaurant_id, id)
);
create index on stock.supplier_entries (supplier_id);
call core.wall_in('stock.supplier_entries', 'select, insert');
create trigger never_changes before update or delete on stock.supplier_entries for each row execute function core.refuse_change();

-- ---------- photos of suppliers' bills. Unlike photos of dishes, only the Back office may see them.
alter table core.files drop constraint files_kind_check, add constraint files_kind_check check (kind in ('dish-photo', 'supplier-bill'));
create or replace function core.enter_by_file(wanted uuid) returns uuid
language plpgsql security definer set search_path = '' as $$
declare
  owner uuid;
begin
  select restaurant_id into owner from core.files where id = wanted and kind = 'dish-photo';
  if found then
    perform set_config('kosh.restaurant', owner::text, true);
  end if;
  return owner;
end $$;

alter table messaging.messages drop constraint messages_kind_check;
alter table messaging.messages add constraint messages_kind_check
  check (kind in ('e-bill', 'z-report', 'personal', 'for-accountant', 'purchase-order'));
