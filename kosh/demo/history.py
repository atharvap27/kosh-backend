"""The past sales of the sample restaurant: about 14 weeks of bills at both outlets, up to the day before this one.

`pnpm --filter @kosh/shared demo` in kosh-frontend writes history.json.gz. The bills move by whole weeks, so that a
Saturday stays a Saturday. They come from a till that is no longer there, and its letter Z is never given out again.
"""

import gzip
import json
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from uuid import UUID, uuid7

from sqlalchemy import Row

from kosh import cash
from kosh.billing import RESTAURANT_SERVICE, Series, credit_notes, financial_year, prefix_in
from kosh.billing.states import place_of_supply
from kosh.billing.sums import Priced, Rules, Totals, totals
from kosh.core.context import Context
from kosh.core.database import Transaction
from kosh.counter import SERVICE_GST, day, here
from kosh.demo import regulars
from kosh.demo.ids import demo_id
from kosh.payments import refunds

LETTER = "Z"
# A few rupees that only make the sample's days add up. Nobody gives such a discount.
FILLER = "Other"
CLOSED_AT = time(23, 50)
# So many days before this one were closed with a Z report.
DAYS_WITH_REPORT = 31
AT_ONCE = 4000
NOTES = (500, 200, 100, 50, 20, 10, 1)
COMPANIES = [
    ("Deccan Softworks Pvt Ltd", "27AAACK4521M1ZH"),
    ("Sahyadri Foods LLP", "27AABCS7788Q1Z9"),
    ("Mula Riverside Events", "27AAFCP3310R1Z4"),
]
# A typing mistake here and there, so that the GST report has something to find.
WRONG_COMPANY = ("Koregaon Design Studio", "27AADCN9042L1Z8")


class Past(NamedTuple):
    """One line of the file."""

    ago: int
    minute: int
    kind: str
    place: str
    guests: int
    captain: str | None
    biller: str
    mobile: str | None
    mode: str
    discount: tuple[int, str] | None
    change: tuple[credit_notes.Kind, str, str, int | None] | None
    is_company: bool
    dishes: list[int]


class Made(NamedTuple):
    """A bill whose money went back, or that was a mistake."""

    past: Past
    order: UUID
    payment: UUID
    at: datetime


async def load_history(context: Context) -> None:
    """Once. Where somebody tried Kosh before, only the days before their first bill are filled."""
    file = json.loads(gzip.decompress(Path(__file__).with_name("history.json.gz").read_bytes()))
    for number, (name, rows) in enumerate(file["outlets"].items()):
        outlet = demo_id("outlet", name)
        if await context.tx.value("select 1 from identity.devices where id = :id", id=demo_id("old till", name)):
            continue
        own = replace(context, outlet=outlet, device=demo_id("old till", name))
        bills = [Past(*row) for row in rows]
        await _Outlet(own, date.fromisoformat(file["today"])).load(regulars.with_names(bills) if number == 0 else bills)
    await _visits(context)


async def _visits(context: Context) -> None:
    """These guests came when their bills say. The file's own dates are only for guests without a bill."""
    await context.tx.run(
        "update customers.customers c set visits = greatest(c.visits, b.bills), last_visit_at = b.last"
        " from (select customer_id, count(*) as bills, max(finished_at) as last from billing.bills"
        "   where customer_id is not null and state in ('paid', 'on-account') group by 1) b where b.customer_id = c.id"
    )


class _Outlet:
    def __init__(self, context: Context, sample_today: date) -> None:
        self.context, self.tx, self.sample_today = context, context.tx, sample_today
        self.same = {"restaurant_id": context.restaurant_id, "outlet_id": context.outlet_id}
        self.till = context.device
        self.rows: dict[str, list[dict[str, object]]] = defaultdict(list)
        # Bills and orders point to these, so they go in first.
        self.rows["identity.approvals"] = []

    async def load(self, bills: list[Past]) -> None:
        self.outlet = await here(self.context)
        until = await self.tx.value(
            "select least(cast(:today as date), (select min(issued_on) from billing.bills where outlet_id = :outlet),"
            " (select min(day) from cash.business_days where outlet_id = :outlet))",
            today=self.outlet.opening_day, outlet=self.context.outlet,
        )  # fmt: skip
        # Whole weeks. The last days of the file may then be too late.
        self.moved = self.sample_today + timedelta(weeks=-((self.sample_today - until).days // 7))
        await self._look_up()
        await self.tx.run(
            "insert into identity.devices (id, restaurant_id, outlet_id, app, name, type, key_hash, paired_at, last_seen_at, removed_at)"
            " values (:id, :restaurant, :outlet, 'Counter', 'Old till', 'Windows', sha256(cast(cast(:id as uuid) as text)::bytea), :first, :last, :last)",
            id=self.till, restaurant=self.context.restaurant, outlet=self.context.outlet,
            first=self._at(date.fromordinal(until.toordinal() - 98)), last=self._at(until),
        )  # fmt: skip
        kept = [past for past in bills if self._day(past) < until]
        kept.sort(key=lambda past: (-past.ago, past.minute))
        made = [made for past in kept if (made := self._add(past, *self._next_number(past)))]
        await self._save()
        for each in made:
            await self._change(each)
        if not await self.tx.value("select 1 from cash.day_reports where outlet_id = :id", id=self.context.outlet):
            await plan_for_many(self.tx)
            for ago in range(DAYS_WITH_REPORT, 0, -1):
                await self._close(until - timedelta(days=ago))
            await plan_as_usual(self.tx)

    async def _look_up(self) -> None:
        rows = await self.tx.all(
            "select d.id, d.name, d.name_hindi, d.hsn, s.name as station, z.name as size, (select sum(r.rate)::integer from menu.tax_rates r"
            "   where r.tax_profile_id = d.tax_profile_id and r.kind in ('cgst', 'sgst') and r.ends_on is null) as rate,"
            " (select p.price from menu.dish_prices p where p.dish_id = d.id and p.size_id is not distinct from z.id and p.outlet_id is null) as price"
            " from menu.dishes d join kitchen.stations s on s.id = d.station_id"
            " left join lateral (select id, name from menu.dish_sizes where dish_id = d.id order by position limit 1) z on true"
        )
        self.dishes: dict[UUID, Row[Any]] = {row.id: row for row in rows}
        found = await self.tx.all("select id, name from floor.tables where outlet_id = :id", id=self.context.outlet)
        self.tables = {row.name: row.id for row in found}
        self.names = {row.id: row.name for row in await self.tx.all("select id, name from identity.people")}
        self.customers = {
            row.mobile: row.id
            for row in await self.tx.all("select id, mobile from customers.customers where archived_at is null")
        }
        self.series: dict[str, tuple[UUID, int]] = {}
        self.manager = await self.tx.value(
            "select p.id from identity.people p join identity.person_roles r on r.person_id = p.id"
            " where r.outlet_id = :id and p.title = 'Manager' and p.archived_at is null order by p.created_at limit 1",
            id=self.context.outlet,
        )

    def _day(self, past: Past) -> date:
        return self.moved - timedelta(days=past.ago)

    def _at(self, on: date, minute: int = 0) -> datetime:
        return cash.start_of(on, self.outlet.zone, cash.NOON) + timedelta(minutes=minute)

    def _next_number(self, past: Past) -> tuple[UUID, int, str]:
        year = financial_year(self._day(past))
        series, last = self.series.get(year) or (uuid7(), 0)
        self.series[year] = series, last + 1
        return series, last + 1, year

    # ---------- bills
    def _add(self, past: Past, series: UUID, number: int, year: str) -> Made | None:
        """The order, its paper and its money, as rows for the tables."""
        order, bill, paper, payment = uuid7(), uuid7(), uuid7(), uuid7()
        on, at, details = self._day(past), self._at(self._day(past), past.minute), self.outlet.details
        opened, biller = at - timedelta(minutes=48), demo_id("person", past.biller)
        captain = demo_id("person", past.captain) if past.captain else None
        customer = self.customers.get(past.mobile) if past.mobile else None
        company = ("", "")
        if past.is_company:
            company = COMPANIES[number % len(COMPANIES)] if number % 25 else WRONG_COMPANY
        dishes = [
            (self.dishes[demo_id("dish", code)], code, count)
            for code, count in zip(past.dishes[::2], past.dishes[1::2], strict=True)
        ]
        off, reason = past.discount if past.discount and past.discount[1] != FILLER else (None, None)
        summed = totals(
            [Priced(dish.price, count, dish.rate) for dish, _, count in dishes],
            Rules(rounding=self.outlet.rounding, service_gst=SERVICE_GST), discount_kind="amount" if off else None, discount_value=off,
        )  # fmt: skip
        approval = self._approve(order, at, biller, summed, reason) if reason else None
        of_order, of_bill = (
            {**self.same, "order_id": order},
            {"restaurant_id": self.context.restaurant, "bill_id": bill},
        )
        self.rows["orders.orders"].append({
            **self.same, "id": order, "channel": "captain" if captain else "website" if past.kind == "pickup" else "counter",
            "kind": past.kind, "state": "closed", "business_day": on, "table_id": self.tables.get(past.place),
            "token": None if past.kind == "dine-in" else past.place, "guests": past.guests, "captain_id": captain, "customer_id": customer,
            "company_gstin": company[1], "company_name": company[0], "company_address": "", "points_used": 0,
            "discount_kind": off and "amount", "discount_value": off, "discount_reason": reason, "discount_by": biller if off else None,
            "discount_approval_id": approval,
            "rounding": self.outlet.rounding, "service_charge": 0, "service_gst": SERVICE_GST, "points_for_rupee": 4, "online_charge": 0,
            "opened_at": opened, "opened_by": captain or biller, "device_id": self.till, "closed_at": at, "closed_by": biller, "version": 1,
        })  # fmt: skip
        self.rows["billing.bill_numbers"].append({
            **of_order, "id": paper, "series_id": series, "number": number, "short": f"{LETTER}{number}", "state": "used",
            "text": f"{prefix_in(details.prefix, year)}{LETTER}{number}", "given_at": opened, "ended_at": at, "new_total": summed.total,
        })  # fmt: skip
        self.rows["billing.bills"].append({
            **of_order, "id": bill, "number_id": paper, "state": "paid", "issued_at": at, "issued_on": on, "business_day": on,
            "finished_at": at, "finished_by": biller, "printed_at": at, "copies": 1, "saved_at": at, "title": "Tax invoice",
            "seller_name": f"{details.name}, {details.outlet}", "seller_legal_name": details.legal_name or details.name,
            "seller_address": details.address, "seller_phone": details.phone, "seller_gstin": details.gstin, "seller_fssai": details.fssai,
            "buyer_name": company[0], "buyer_gstin": company[1], "buyer_address": "", "place_of_supply": place_of_supply(details.gstin),
            "kind": past.kind, "place": _place(past), "guests": past.guests, "served_by": self.names[captain or biller],
            "customer_id": customer, **_sums(summed),
        })  # fmt: skip
        for position, (dish, code, count) in enumerate(dishes, 1):
            line = {
                "position": position, "dish_id": dish.id, "code": code, "name": dish.name, "name_hindi": dish.name_hindi,
                "quantity": count * 1000, "unit_price": dish.price, "gst_rate": dish.rate, "restaurant_id": self.context.restaurant,
            }  # fmt: skip
            self.rows["orders.order_lines"].append({
                **line, "id": uuid7(), "order_id": order, "size": dish.size, "note": "", "station": dish.station, "kitchen": "served", "hsn": dish.hsn,
            })  # fmt: skip
            self.rows["billing.bill_lines"].append({
                **line, "bill_id": bill, "details": dish.size or "", "amount": count * dish.price, "hsn": dish.hsn or RESTAURANT_SERVICE,
            })  # fmt: skip
        self.rows["billing.bill_taxes"] += [
            {**of_bill, "kind": kind, "rate": part.rate // 2, "taxable": part.taxable, "amount": part.half}
            for part in summed.taxes
            for kind in ("cgst", "sgst")
        ]
        if off:
            self.rows["billing.bill_adjustments"].append(
                {
                    **of_bill,
                    "kind": "discount",
                    "amount": summed.discount,
                    "reason": reason,
                    "person_id": biller,
                    "approval_id": approval,
                }
            )
        self.rows["payments.payments"].append({
            **of_order, "id": payment, "purpose": "bill", "method": past.mode, "amount": summed.total, "extra": 0, "at": at, "business_day": on,
            "customer_id": customer, "person_id": biller, "device_id": self.till, "drawer_id": self.till if past.mode == "cash" else None,
            "provider": "by-hand", "reference": "", "card_last4": "", "approval_code": "",
        })  # fmt: skip
        return Made(past, order, payment, at + timedelta(minutes=4)) if past.change else None

    def _approve(self, order: UUID, at: datetime, biller: UUID, summed: Totals, reason: str) -> UUID | None:
        """A manager agreed to every large discount."""
        # The sample's discounts are whole rupees, so 10% may be a little more.
        if self.manager is None or summed.discount * 100 <= summed.subtotal * (self.outlet.details.discount_limit + 1):
            return None
        approval, about = uuid7(), {**self.same, "device_id": self.till, "subject_id": order, "amount": summed.discount}
        self.rows["identity.approvals"].append({
            **about, "id": approval, "action": "discount", "asked_by": biller, "approver_id": self.manager, "decided_at": at, "used_at": at,
        })  # fmt: skip
        self.rows["core.audit_log"].append({
            **about, "id": uuid7(), "at": at, "action": "discount.large", "person_id": biller, "approver_id": self.manager, "after": {"reason": reason},
        })  # fmt: skip
        return approval

    async def _save(self) -> None:
        await insert_many(self.tx, "billing.number_series", [
            {**self.same, "id": series, "device_id": self.till, "letter": LETTER, "kind": "bill", "financial_year": year, "last_number": last}
            for year, (series, last) in self.series.items()
        ])  # fmt: skip
        for table, rows in self.rows.items():
            await insert_many(self.tx, table, rows)
        self.rows.clear()

    # ---------- what happened to them later, and the end of each day
    async def _change(self, made: Made) -> None:
        if made.past.change is None:
            return
        kind, reason, person, line = made.past.change
        context, on = replace(self.context, person=demo_id("person", person)), self._day(made.past)
        bill = await credit_notes.lock_bill(context, made.order)
        chosen = [] if line is None else [credit_notes.Chosen(line + 1, 1)]
        amount = await credit_notes.worth(context, bill, chosen) if chosen else bill.total
        series = Series(context.outlet_id, None, self.outlet.details.prefix, financial_year(on))
        note = await credit_notes.issue(
            context, bill, kind, amount, chosen, series=series, issued_on=on, day=on, reason=reason, at=made.at
        )
        method = made.past.mode
        back = refunds.Back(made.payment, amount, method, by_company=False)  # type: ignore[arg-type]
        await refunds.give_back(context, note.id, back, reason, on, self.till if method == "cash" else None)
        action = "bill.voided" if kind == "void" else "bill.refunded"
        await self._log(context, action, made.order, made.at, amount, reason=reason, credit_note=note.short)

    async def _log(
        self, context: Context, action: str, subject: UUID, at: datetime, amount: int, **after: object
    ) -> None:
        line = {"id": uuid7(), "at": at, "action": action, "person_id": context.person, "device_id": self.till}
        await insert_many(
            self.tx, "core.audit_log", [{**self.same, **line, "subject_id": subject, "amount": amount, "after": after}]
        )

    async def _close(self, on: date) -> None:
        """Counts exactly what should be there, and saves the Z report."""
        at = datetime.combine(on, CLOSED_AT, self._at(on).tzinfo)
        person = await self.tx.value(
            "select finished_by from billing.bills where outlet_id = :outlet and business_day = :day order by finished_at desc limit 1",
            outlet=self.context.outlet, day=on,
        )  # fmt: skip
        context, row = replace(self.context, person=person), uuid7()
        opened = self._at(on, -30)
        await insert_many(
            self.tx, "cash.business_days", [{**self.same, "id": row, "day": on, "opened_at": opened, "closed_at": at}]
        )
        opening, till = self.outlet.details.opening_cash, self.context.device
        if till is None:
            raise RuntimeError("The old till is this device")
        drawer = await day.drawer_of(context, await cash.count_of(context, row, till, opening), till, on)
        for value, pieces in _in_notes(drawer.expected):
            await cash.save_pieces(context, drawer.count.id, value, pieces)
        await cash.finish_count(context, drawer.count.id, drawer.expected, drawer.expected)
        drawer = replace(drawer, count=await cash.count_of(context, row, till, opening))
        number = await cash.next_report_number(context, context.outlet_id)
        content = await day.z_report(context, context.outlet_id, on, [drawer], [], number, at)
        total = content["report"]["total"]
        report = await cash.save_report(context, context.outlet_id, on, number, total, content, None, at)
        await self._log(context, "day.closed", report, at, total, day=str(on), report=number)


def _place(past: Past) -> str:
    if past.kind == "dine-in":
        return f"Table {past.place.removeprefix('T')}"
    return f"{'Takeaway' if past.kind == 'takeaway' else 'Pickup'} {past.place}"


def _sums(summed: Totals) -> dict[str, int]:
    names = ("subtotal", "discount", "points", "service_charge", "online_charge", "taxable", "round_off", "total")
    return {name: getattr(summed, name) for name in names} | {"cgst": summed.half_tax, "sgst": summed.half_tax}


def _in_notes(amount: int) -> Iterator[tuple[int, int]]:
    """Paise as notes, and the rest as coins."""
    left = amount // 100
    for value in NOTES:
        pieces, left = divmod(left, value)
        if pieces:
            yield value, pieces


async def plan_for_many(tx: Transaction) -> None:
    """The database has not counted the new bills yet. It would go through all of them once for each payment."""
    await tx.run("set local enable_nestloop = off")
    # That looks so much work to it that it would first compile each question, for half a second.
    await tx.run("set local jit = off")


async def plan_as_usual(tx: Transaction) -> None:
    await tx.run("set local enable_nestloop to default")
    await tx.run("set local jit to default")


async def insert_many(tx: Transaction, table: str, rows: Sequence[Mapping[str, object]]) -> None:
    """Many rows with few questions to the database, because the online one is far away."""
    for start in range(0, len(rows), AT_ONCE):
        part = rows[start : start + AT_ONCE]
        columns = ", ".join(part[0])
        await tx.run(
            f"insert into {table} ({columns}) select {columns} from jsonb_populate_recordset(null::{table}, cast(:rows as jsonb))",  # noqa: S608
            rows=json.dumps(part, default=str),
        )
