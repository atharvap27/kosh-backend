"""What Kosh no longer needs goes by itself, and what the tax office may ask for stays."""

from uuid import UUID, uuid4

import pytest

from kosh.counter import forgetting
from kosh.counter.forgetting import forget_old
from kosh.settings import get_settings
from tests.offline_till import OfflineTill
from tests.test_customers import NEHA, add
from tests.test_guests import MOBILE, Guests
from tests.test_stock import Store
from tests.test_walls import _restaurant_id

KG = 1000
KEPT = ("billing", "payments", "cash", "staff.payslips", "staff.pay_months", "stock.supplier_entries", "customers.consents",
        "core.audit_log", "identity.approvals", "identity.people", "menu.dishes", "floor.tables")  # fmt: skip
# Makes everything of one restaurant older, past every rule that something never changes.
OLDER = """do $$
declare
  it record;
begin
  perform set_config('session_replication_role', 'replica', true);
  for it in
    select c.oid::regclass as name, string_agg(format('%1$I = %1$I - interval ''{age}''', a.attname), ', ') as moves
    from pg_attribute a join pg_class c on c.oid = a.attrelid
    where c.relkind = 'r' and c.relnamespace::regnamespace::text not like 'pg%' and a.attnum > 0 and a.attgenerated = ''
      and a.atttypid in ('date'::regtype, 'timestamptz'::regtype)
      and exists (select from pg_attribute r where r.attrelid = c.oid and r.attname = 'restaurant_id')
    group by c.oid
  loop
    execute format('update %s set %s where restaurant_id = %L', it.name, it.moves, '{restaurant}');
  end loop;
end $$"""


class Past:
    """One restaurant that did a bit of everything, and what the database holds of it."""

    def __init__(self, place, database, admin, admin_rows):
        self.place, self.database, self.admin, self.rows = place, database, admin, admin_rows

    async def live(self, browser, monkeypatch):
        place, office = self.place, self.place.restaurant.office
        self.id = await _restaurant_id(self.database, place.restaurant)
        self.store = await Store(place).fill()
        await self.store.cook()
        await self.store.receive(await self.store.order())
        self.draft = await self.store.order(send=False)
        self.neha = await add(office, note="Allergic to nuts", agreed=True)
        self.bill = await place.start("Dal", "Naan")
        line = f"/bills/{self.bill['id']}/lines/{self.bill['lines'][0]['id']}"
        await place.till.do("PUT", line, {"code": place.dishes["Dal"], "note": "For Rohan"})
        await place.till.do("PUT", f"/bills/{self.bill['id']}/customer", {"customer": self.neha})
        await place.till.do("POST", f"/bills/{self.bill['id']}/kots", {})
        await place.pay(self.bill, 26300)
        await place.till.do("POST", f"/bills/{self.bill['id']}/ebill", {"mobile": NEHA})
        self.cancelled = (await place.start("Lassi"))["id"]
        for what in ("hold", "cancel"):
            await place.till.do("POST", f"/bills/{self.cancelled}/{what}", {"reason": "For Rohan"})
        self.owing = await add(office, "9822000197", "Rohan")
        later = await place.start("Dal")
        await place.till.do("PUT", f"/bills/{later['id']}/customer", {"customer": self.owing})
        await place.pay(later, 21000, "later")
        guests = await Guests(place, browser, self.admin).open()
        monkeypatch.setattr(get_settings(), "pickup_outlet", UUID(guests.outlet))
        number, _ = await guests.pay(browser("guest"), "Dal")
        accepted = await guests.answer(number)
        await place.pay({"id": accepted["billId"]}, 0, "online")
        number = await guests.order(await guests.sit(), "Naan", note="For Rohan")
        await guests.answer(number, "reject")
        await office.do("POST", f"/office/post-talks/{uuid4()}", {"id": str(uuid4()), "said": "An offer for Rohan"})
        await office.do("POST", "/office/posts/pictures", {"id": str(uuid4()), "shows": "A plate of Dal"})
        asked = {
            "id": str(uuid4()),
            "action": "discount",
            "subject": later["id"],
            "amount": 5000,
            "reason": "For Rohan",
        }
        await place.till.do("POST", "/approvals/requests", asked)
        group = str(uuid4())
        await place.phone.do(
            "POST",
            "/waitlist",
            {"id": group, "name": "Rohan", "guests": 2, "mobile": "9822000197", "note": "For Rohan"},
        )
        await place.phone.do("PUT", f"/waitlist/{group}/left", {"left": True})
        await self.admin(
            "insert into kitchen.notes (id, restaurant_id, outlet_id, note, ends_on)"
            f" select gen_random_uuid(), restaurant_id, id, 'Naan first', current_date from restaurants.outlets where restaurant_id = '{self.id}'"
        )
        await self.admin(
            "insert into customers.invitations (id, restaurant_id, customer_id, reason, valid_until, message, state, decided_at)"
            f" values (gen_random_uuid(), '{self.id}', '{self.owing}', 'Away', current_date, 'We miss you', 'sent', now())"
        )
        return self

    async def grow_older(self, age):
        await self.admin(OLDER.format(age=age, restaurant=self.id))

    async def held(self):
        """Every row, as text, by table."""
        tables = await self.rows(
            "select c.oid::regclass::text from pg_class c join pg_attribute a on a.attrelid = c.oid and a.attname = 'restaurant_id'"
            " where c.relkind = 'r' order by 1"
        )
        found = {}
        for (table,) in tables:
            rows = await self.rows(f"select t::text from {table} t where restaurant_id = '{self.id}' order by 1")
            found[table] = [row[0] for row in rows]
        return found


@pytest.fixture
async def past(place, browser, database, admin, admin_rows, monkeypatch):
    return await Past(place, database, admin, admin_rows).live(browser, monkeypatch)


def _without_times(value):
    if isinstance(value, dict):
        return {key: _without_times(each) for key, each in value.items() if key != "day"}
    if isinstance(value, list):
        return [_without_times(each) for each in value]
    return "a time" if isinstance(value, int) and value > 10**12 else value


def kept(held):
    return {table: rows for table, rows in held.items() if table.startswith(KEPT)}


async def test_nothing_goes_too_early(past, database):
    before = await past.held()
    await forget_old(database)
    assert await past.held() == before
    # After 23 months, orders, stock and customers are all there.
    await past.grow_older("23 months")
    before = await past.held()
    await forget_old(database)
    after = await past.held()
    gone = {table for table in before if before[table] != after[table]}
    assert gone == {
        "messaging.messages", "customers.invitations", "core.commands", "core.jobs",
        "identity.sessions", "ai.calls", "promote.chat_turns", "floor.waiting_groups",
    }  # fmt: skip


async def test_technical_records_go_after_30_days(past, database, browser):
    till = await OfflineTill.of(past.place)
    till.cook(till.start("Dal"))
    await till.send()
    last = (await past.rows(f"select max(number) from core.commands where device_id = '{till.device}'"))[0][0]
    await past.grow_older("31 days")
    await forget_old(database)
    after = await past.held()
    assert len(after["core.commands"]) == 1, "only the till's last number"
    assert (await past.rows(f"select max(number) from core.commands where device_id = '{till.device}'"))[0][0] == last
    assert after["core.jobs"] == after["identity.sessions"] == after["printing.print_jobs"] == []
    assert after["messaging.messages"] and after["orders.order_lines"] and after["kitchen.kots"]
    assert after["floor.table_visits"], "the order from the table still needs it"
    # That a group came and left is kept, but not who it was.
    who = await past.rows(
        f"select name, mobile, note, guests from floor.waiting_groups where restaurant_id = '{past.id}'"
    )
    assert [tuple(row) for row in who] == [("", "", "", 2)]


async def test_after_two_years_only_the_books_are_left(past, database):
    await past.grow_older("25 months")
    before = await past.held()
    quantities = before["stock.outlet_items"]
    await forget_old(database)
    after = await past.held()
    assert kept(after) == {
        **kept(before),
        # Two more lines: Kosh removed Neha and the guest who ordered for pickup.
        "core.audit_log": after["core.audit_log"],
        "customers.consents": after["customers.consents"],
    }
    assert len(after["core.audit_log"]) == len(before["core.audit_log"]) + 2
    assert len(after["customers.consents"]) == len(before["customers.consents"]), "the proof stays"
    for table in ("messaging.messages", "kitchen.kots", "kitchen.kot_lines",
                  "kitchen.kot_orders", "floor.table_visits", "stock.entries", "kitchen.notes", "promote.chat_turns",
                  "customers.invitations", "identity.approval_requests", "floor.waiting_groups"):  # fmt: skip
        assert before[table] and not after[table], table
    assert after["stock.outlet_items"] == quantities
    # The dishes on a bill stay, those of a cancelled order go.
    assert not any(past.cancelled in row for row in after["orders.order_lines"])
    assert len(after["orders.order_lines"]) == len(before["orders.order_lines"]) - 1
    # What a supplier sent stays with his bill. The draft goes.
    assert [past.draft in row for row in after["stock.purchase_orders"]] == [False]
    # The paid pickup order stays for its payment, without its content. The refused one goes.
    assert len(after["orders.order_requests"]) == 1
    # Neha owes nothing. Rohan does, so his name has to stay.
    everything = " ".join(row for table, rows in after.items() if table not in kept(after) for row in rows)
    for word in (NEHA, "Neha", "Allergic", "For Rohan", MOBILE, "Rohan Mehta"):
        assert word not in everything, word
    assert "9822000197" in everything
    await forget_old(database)
    assert await past.held() == after


async def test_an_old_bill_can_still_be_opened(past, database, place):
    office = place.restaurant.office
    before = await office.get(f"/office/sales/{past.bill['id']}")
    await past.grow_older("25 months")
    await forget_old(database)
    # The sign-in is too old by now, too.
    await past.admin("update identity.sign_in_codes set asked_at = asked_at - interval '1 hour'")
    await office.do("POST", "/office/codes", {"mobile": place.restaurant.mobile})
    await place.restaurant.type_code(place.restaurant.phones.codes[place.restaurant.mobile])
    after = await office.get(f"/office/sales/{past.bill['id']}")
    assert [line["name"] for line in after["bill"]["lines"]] == ["Dal", "Naan"]
    before["bill"]["customer"], before["bill"]["lines"][0]["note"] = None, ""
    # Its times are 25 months earlier now.
    assert _without_times(after) == _without_times(before)
    # The owner reads who removed the customers.
    lines = (await office.get("/office/activity?group=other"))["lines"]
    assert [line["who"] for line in lines if line["what"].startswith("Deleted a customer")] == ["Kosh", "Kosh"]


async def test_many_rows_go_in_small_portions(past, database, monkeypatch):
    monkeypatch.setattr(forgetting, "PORTION", 2)
    await past.grow_older("25 months")
    await forget_old(database)
    after = await past.held()
    assert (
        after["core.commands"] == after["kitchen.kots"] == after["stock.entries"] == after["messaging.messages"] == []
    )


async def test_others_are_not_touched(past, database, other_restaurant):
    await other_restaurant.add_person("Cashier", "1234")
    other = await _restaurant_id(database, other_restaurant)
    await past.grow_older("25 months")
    query = f"select count(*) from core.commands where restaurant_id = '{other}'"
    before = await past.rows(query)
    await forget_old(database)
    assert await past.rows(query) == before and before[0][0] > 0
