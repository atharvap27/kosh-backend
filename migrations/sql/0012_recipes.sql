-- What Kosh thinks goes into one plate. It counts only after the owner said yes to it.
create table stock.suggested_recipes (
  dish_id uuid primary key,
  restaurant_id uuid not null,
  -- [{"name": "Paneer", "unit": "kg", "kind": "Dairy", "quantity": 180}], in thousandths of the unit.
  parts jsonb not null,
  -- What the owner should look at, such as "The page does not say if it is with bone".
  note text not null default '' check (length(note) <= 200),
  state text not null default 'waiting' check (state in ('waiting', 'accepted', 'refused')),
  written_at timestamptz not null default now(),
  decided_at timestamptz,
  decided_by uuid,
  check ((state = 'waiting') = (decided_at is null)),
  foreign key (restaurant_id, dish_id) references menu.dishes (restaurant_id, id)
);
call core.wall_in('stock.suggested_recipes', 'select, insert, update');

-- Whether Kosh is writing right now, and why the last time did not work.
create table stock.recipe_runs (
  restaurant_id uuid primary key references restaurants.restaurants,
  started_at timestamptz not null default now(),
  ended_at timestamptz,
  problem text
);
call core.wall_in('stock.recipe_runs', 'select, insert, update');
