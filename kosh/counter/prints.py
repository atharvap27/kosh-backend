"""What a bill, a kitchen ticket and a Z report look like on paper."""

import asyncio
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Row

from kosh import billing, cash, customers, kitchen, payments, printing
from kosh.billing import figures
from kosh.core.context import Context
from kosh.core.problems import not_found, refused
from kosh.core.times import now
from kosh.core.words import money
from kosh.counter import Here, here
from kosh.counter.settling import Paper as TillPaper
from kosh.counter.settling import print_paper
from kosh.printing.paper import HUGE, LARGE, Paper, printed
from kosh.printing.printers import printers

MODES = {"upi": "UPI", "cash": "Cash", "card": "Card", "online": "Online", "later": "On account"}
SERVE = {"with-mains": "Serve with the mains", "after-mains": "Serve after the mains"}


def _when(at: datetime, zone: str) -> str:
    local = at.astimezone(ZoneInfo(zone))
    return f"{local.day} {local:%b %Y}, {local.hour % 12 or 12}:{local:%M %p}".replace("AM", "am").replace("PM", "pm")


# ---------- asking for a print
async def print_now(
    context: Context, kind: printing.Kind, subject: UUID | int, printer: printing.Printer, job: UUID | None = None,
    paper: TillPaper | None = None,
) -> UUID:  # fmt: skip
    """`subject` is the order of a bill, the ID or number of a KOT, or the number of a Z report."""
    is_duplicate, found = False, None
    if kind == "bill" and isinstance(subject, UUID):
        found, is_duplicate = await print_paper(context, subject, paper)
    elif isinstance(subject, UUID):
        found = (await kitchen.ticket_by_id(context, subject)).id
    elif kind == "kot":
        ticket = await kitchen.ticket(context, subject)
        found = ticket.id if ticket else None
    else:
        report = await cash.report_of(context, context.outlet_id, number=subject)
        found = report.id if report else None
    if found is None:
        raise not_found("What you want to print")
    return await printing.add_job(context, kind, found, printer, is_duplicate=is_duplicate, job=job)


async def file_of(context: Context, job: UUID) -> tuple[str, bytes]:
    """The name and the content of the PDF. The name starts with the printer that it is for."""
    row, outlet = await printing.job_of(context, job), await here(context)
    # The kitchen's paper is always wide.
    size = "80 mm" if row.printer == "kitchen" else outlet.details.paper
    named = await printers(context, outlet.outlet)
    if row.kind == "kot":
        name, slips = await _kots(context, outlet, row, [each for each in named if each.prints == "kots"])
        return f"{', '.join(slips)} - {name}.pdf", await asyncio.to_thread(printed, size, list(slips.values()))
    printer = next((each.name for each in named if each.prints == "bills"), row.printer.title())
    if row.kind == "bill":
        name, draw = await _bill(context, outlet, row.subject_id, is_duplicate=row.is_duplicate)
    else:
        name, draw = await _z_report(context, outlet, row.subject_id)
    draws = [draw]
    if row.kind == "bill" and outlet.details.kitchen_prices and not row.is_duplicate:
        draws.append(_kitchen_copy(draw))
    return f"{printer} - {name}.pdf", await asyncio.to_thread(printed, size, draws)


def _kitchen_copy(draw: Callable[[Paper], None]) -> Callable[[Paper], None]:
    def copy(paper: Paper) -> None:
        paper.text("KITCHEN COPY", size=LARGE, bold=True, align="C")
        draw(paper)

    return copy


type Drawn = tuple[str, Callable[[Paper], None]]


async def sample_bill(context: Context) -> tuple[str, bytes]:
    """The last bill once more, with the look that is saved now."""
    outlet = await here(context)
    bill = await billing.last_finished(context, outlet.outlet)
    if bill is None:
        raise refused("Make a first bill at the counter. Then you can print a sample here.")
    name, draw = await _bill(context, outlet, bill.id, is_duplicate=True)
    return f"Sample - {name}.pdf", await asyncio.to_thread(printed, outlet.details.paper, [draw])


async def test_slip(context: Context, printer: UUID) -> tuple[str, bytes]:
    outlet = await here(context)
    name = next((each.name for each in await printers(context, outlet.outlet) if each.id == printer), None)
    if name is None:
        raise not_found("This printer")

    def draw(paper: Paper) -> None:
        paper.text(name, size=LARGE, bold=True, align="C")
        paper.rule()
        paper.text(f"This is a test. दाल, {money(124050)}", align="C")

    return f"{name} - Test.pdf", await asyncio.to_thread(printed, outlet.details.paper, [draw])


# ---------- a bill
async def _bill(context: Context, outlet: Here, bill_id: UUID, *, is_duplicate: bool) -> Drawn:
    bill, lines, taxes, _ = await billing.paper(context, bill_id)
    paid = (await payments.of_orders(context, [bill.order_id]))[bill.order_id]
    guest = (await customers.by_ids(context, [bill.customer_id])).get(bill.customer_id) if bill.customer_id else None
    replaces, details = await billing.old_numbers(context, bill.id), outlet.details

    def draw(paper: Paper) -> None:
        _seller(paper, bill)
        paper.rule()
        paper.text(bill.title, bold=True, align="C")
        paper.text(f"No. {bill.number}", bold=True)
        paper.text(_when(bill.issued_at, outlet.zone))
        paper.text(
            ", ".join(
                part
                for part in (bill.place, f"{bill.guests} guests" if bill.guests > 1 else "", bill.served_by)
                if part
            )
        )
        if replaces:
            paper.text(f"Replaces bill {', '.join(replaces)}")
        if is_duplicate:
            paper.text("DUPLICATE", bold=True, align="C")
        if bill.state == "cancelled" or bill.state == "replaced":
            paper.text("CANCELLED", size=LARGE, bold=True, align="C")
        if bill.buyer_gstin or bill.buyer_name:
            paper.text(f"Bill to: {bill.buyer_name}")
            paper.text(bill.buyer_address)
            paper.text(f"GSTIN {bill.buyer_gstin}" if bill.buyer_gstin else "")
        elif guest and details.customer:
            paper.text(f"{guest.name}, {guest.mobile[:5]} {guest.mobile[5:]}")
        paper.rule()
        _bill_lines(paper, lines, with_hindi=details.hindi)
        paper.rule()
        _bill_sums(paper, bill, taxes)
        for payment in paid:
            paper.pair(
                f"Paid by {MODES[payment.method].replace('On account', 'account, later')}", money(payment.counted)
            )
        if tips := sum(payment.tip for payment in paid):
            paper.pair("Tip, thank you", money(tips))
        paper.space()
        if bill.place_of_supply:
            paper.text(f"Place of supply: {bill.place_of_supply}")
        if details.upi_qr and details.upi_id and not paid and bill.state == "printed":
            amount = f"{bill.total / 100:.2f}"
            paper.space()
            paper.qr_code(f"upi://pay?pa={details.upi_id}&am={amount}&cu=INR&tn=Bill%20{bill.short}", 24)
            paper.text("Scan to pay by UPI", align="C")
        if bill.service_charge:
            paper.text("Paying the service charge is your choice.", align="C")
        paper.space()
        paper.text(details.message, align="C")

    return f"Bill {bill.short}", draw


def _seller(paper: Paper, bill: Row[Any]) -> None:
    paper.text(bill.seller_name, size=LARGE, bold=True, align="C")
    if bill.seller_legal_name and not bill.seller_name.startswith(bill.seller_legal_name):
        paper.text(bill.seller_legal_name, align="C")
    paper.text(bill.seller_address, align="C")
    paper.text(f"Phone {bill.seller_phone}" if bill.seller_phone else "", align="C")
    paper.text(f"GSTIN {bill.seller_gstin}" if bill.seller_gstin else "", align="C")
    paper.text(f"FSSAI {bill.seller_fssai}" if bill.seller_fssai else "", align="C")


def _bill_lines(paper: Paper, lines: Sequence[Row[Any]], *, with_hindi: bool) -> None:
    codes = {line.hsn for line in lines}
    for line in lines:
        name = f"{line.name} {line.name_hindi}".strip() if with_hindi else line.name
        quantity = line.quantity // 1000
        paper.pair(f"{quantity} x {name}", money(line.amount))
        extra = [
            line.details,
            f"{money(line.unit_price)} each" if quantity > 1 else "",
            f"HSN {line.hsn}" if len(codes) > 1 else "",
        ]
        paper.text(", ".join(part for part in extra if part), size=7.5)
    if len(codes) == 1:
        paper.text(f"SAC {codes.pop()}", size=7.5)


def _bill_sums(paper: Paper, bill: Row[Any], taxes: Sequence[Row[Any]]) -> None:
    paper.pair("Subtotal", money(bill.subtotal))
    for label, amount in (
        ("Discount", -bill.discount), ("Points used", -bill.points), ("Service charge", bill.service_charge),
        ("Online payment charge", bill.online_charge),
    ):  # fmt: skip
        if amount:
            paper.pair(label, money(amount))
    for tax in taxes:
        if tax.rate:
            paper.pair(f"{tax.kind.upper()} {tax.rate / 100:g}% on {money(tax.taxable)}", money(tax.amount))
    if bill.round_off:
        paper.pair("Round off", money(bill.round_off))
    paper.pair("Total", money(bill.total), size=LARGE, bold=True)


# ---------- a kitchen ticket
async def _kots(
    context: Context, outlet: Here, job: Row[Any], named: Sequence[Row[Any]]
) -> tuple[str, dict[str, Callable[[Paper], None]]]:
    """One slip for each printer that gets some of these dishes. What no printer takes goes to "Kitchen"."""
    ticket = await kitchen.ticket_by_id(context, job.subject_id)
    lines, slips = ticket.lines or [], {}
    for printer in named:
        own = [line for line in lines if printer.station in (None, line["station"])]
        if own:
            slips[printer.name] = _kot(ticket, own, outlet.zone)
    taken = {printer.station for printer in named}
    left = [] if None in taken else [line for line in lines if line["station"] not in taken]
    if left or not slips:
        slips[job.printer.title()] = _kot(ticket, left, outlet.zone)
    return f"KOT {ticket.number}", slips


def _kot(ticket: Row[Any], lines: list[dict[str, Any]], zone: str) -> Callable[[Paper], None]:
    def draw(paper: Paper) -> None:
        paper.text(ticket.place, size=HUGE, bold=True, align="C")
        paper.text(f"KOT {ticket.number}, {_when(ticket.sent_at, zone)}", align="C")
        paper.text(ticket.asked_by, align="C")
        paper.text(SERVE.get(ticket.serve or "", ""), bold=True, align="C")
        paper.rule()
        for line in lines:
            words = f"{line['quantity']} x {line['name']}{' - CANCELLED' if line['cancelled'] else ''}"
            paper.text(words, size=LARGE, bold=True)
            paper.text(line["details"], size=10)

    return draw


# ---------- the end of a day
async def _z_report(context: Context, outlet: Here, report_id: UUID) -> Drawn:
    row = await cash.report_by_id(context, report_id)
    report, more = row.report["report"], row.report["details"]
    closed = datetime.fromtimestamp(report["closed_at"] / 1000, ZoneInfo(outlet.zone))
    late = await figures.came_later(context, outlet.outlet, row.day, closed)

    def draw(paper: Paper) -> None:
        paper.text(f"{outlet.details.name}, {outlet.details.outlet}", size=LARGE, bold=True, align="C")
        paper.text(f"Z report {row.number} for {row.day.day} {row.day:%b %Y}", bold=True, align="C")
        paper.text(f"Closed {_when(closed, outlet.zone)} by {report['closed_by']}", align="C")
        paper.rule()
        paper.pair("Bills", str(report["bills"]))
        for label, name in (
            ("Sales before tax", "before_tax"),
            ("CGST", "cgst"),
            ("SGST", "sgst"),
            ("Round off", "round_off"),
        ):
            paper.pair(label, money(report[name]))
        paper.pair("Total", money(report["total"]), size=LARGE, bold=True)
        parts = report["part_payments"]
        for label, name in (
            ("Paid on open bills", "on_open_bills"),
            ("Paid on earlier days", "on_earlier_days"),
            ("Old dues paid", "old_dues"),
        ):
            if amount := sum(parts[name].values()):
                paper.pair(label, money(-amount if name == "on_earlier_days" else amount))
        paper.rule()
        for mode in report["modes"]:
            paper.pair(MODES[mode["mode"]], money(mode["amount"]))
        paper.pair(f"Not paid, {report['unpaid']['bills']} bills", money(report["unpaid"]["amount"]))
        paper.pair("Discounts", money(report["discounts"]))
        paper.pair(f"Voids, {report['voids']['bills']} bills", money(report["voids"]["amount"]))
        # Reports from before phase 4 do not have this line.
        if report.get("refunds", {}).get("amount"):
            paper.pair(f"Refunds, {report['refunds']['bills']} bills", money(report["refunds"]["amount"]))
        for mode, tips in report.get("tips", {}).items():
            paper.pair(f"Tips, {MODES[mode]}, not in the sales", money(tips))
        for till in more["tills"]:
            paper.rule()
            paper.text(f"Cash of {till['name']}", bold=True)
            for label, name in (
                ("Opening cash", "opening"),
                ("Received", "received"),
                ("Tips", "tips"),
                ("Paid out", "paid_out"),
                ("Expected", "expected"),
                ("Counted", "counted"),
            ):
                if name != "tips" or till.get(name):
                    paper.pair(label, money(till[name]))
            paper.pair("Difference", money(till["counted"] - till["expected"]), bold=True)
            paper.text(", ".join(part for part in (till["reason"], till["note"]) if part))
        for name in more["not_counted"]:
            paper.text(f"{name} did not count its cash.", bold=True)
        if more["by_hand"]:
            paper.rule()
            paper.text("Marked as paid by hand. Compare these with the bank.", bold=True)
            for each in more["by_hand"]:
                paper.pair(f"{each['bill']}, {MODES[each['mode']]}, {each['proof']}", money(each["amount"]))
        if late:
            paper.rule()
            tills = ", ".join(dict.fromkeys(bill.till for bill in late if bill.till))
            paper.text(f"Came later{f' from {tills}' if tills else ''}, after closing", bold=True)
            for bill in late:
                paper.pair(f"Bill {bill.short}, {_when(bill.at, outlet.zone)}", money(bill.total))
            paper.pair("Total with these", money(report["total"] + sum(bill.total for bill in late)), bold=True)
        paper.space()
        paper.text(f"Saved {_when(now(), outlet.zone)}", size=7.5, align="C")

    return f"Z report {row.number}", draw
