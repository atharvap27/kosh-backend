"""The GSTR-1 file for the GST portal, in the portal's own JSON shape. One file for each GSTIN."""

from datetime import date
from itertools import groupby
from typing import Any

from sqlalchemy import Row

from kosh.billing import gst
from kosh.billing.gst import Dates
from kosh.core.context import Context

type Json = dict[str, Any]
# The numbers that the portal gives to kinds of papers.
INVOICES, CREDIT_NOTES = 1, 5


async def files(context: Context, dates: Dates) -> list[Json]:
    companies, others = await gst.for_companies(context, dates), await gst.for_others(context, dates)
    codes, numbers = await gst.by_code(context, dates), await gst.numbers_used(context, dates)
    sellers = sorted({row.seller_gstin for row in [*companies, *others, *codes, *numbers]} - {""})
    return [
        _file(gstin, dates.last, *([row for row in rows if row.seller_gstin == gstin] for rows in (companies, others, codes, numbers)))
        for gstin in sellers
    ]  # fmt: skip


def _file(
    gstin: str, last: date, companies: list[Row[Any]], others: list[Row[Any]], codes: list[Row[Any]], numbers: list[Row[Any]]
) -> Json:  # fmt: skip
    state = gstin[:2]
    file: Json = {"gstin": gstin, "fp": f"{last:%m%Y}"}
    bills = _papers([row for row in companies if row.note_id is None], state, "inv", "inum", "idt")
    notes = _papers([row for row in companies if row.note_id is not None], state, "nt", "nt_num", "nt_dt")
    for company in notes:
        for note in company["nt"]:
            note["ntty"] = "C"
    if bills:
        file["b2b"] = bills
    if notes:
        file["cdnr"] = notes
    taxed = [row for row in others if row.rate > 0 and not row.to_company]
    if taxed:
        file["b2cs"] = [{"sply_ty": "INTRA", "pos": state, "typ": "OE", **_amounts(row)} for row in taxed]
    untaxed = [row for row in others if row.rate == 0]
    if untaxed:
        file["nil"] = {
            "inv": [
                {"sply_ty": "INTRAB2B" if row.to_company else "INTRAB2C", "expt_amt": 0, "nil_amt": _rupees(row.taxable), "ngsup_amt": 0}
                for row in untaxed
            ]
        }  # fmt: skip
    file["hsn"] = {
        "hsn_b2b": [_code(row, place) for place, row in enumerate((row for row in codes if row.to_company), 1)],
        "hsn_b2c": [_code(row, place) for place, row in enumerate((row for row in codes if not row.to_company), 1)],
    }
    file["doc_issue"] = {
        "doc_det": [
            {"doc_num": code, "docs": [_used(row, place) for place, row in enumerate(own, 1)]}
            for code, kind in ((INVOICES, "bill"), (CREDIT_NOTES, "credit-note"))
            if (own := [row for row in numbers if row.kind == kind])
        ]
    }
    return file


def _papers(rows: list[Row[Any]], state: str, papers: str, number: str, day: str) -> list[Json]:
    """Bills or credit notes for companies, together for each company."""
    result = []
    for company, own in groupby(sorted(rows, key=lambda row: row.buyer_gstin), key=lambda row: row.buyer_gstin):
        made = []
        for text, parts in groupby(own, key=lambda row: row.number):
            rates = list(parts)
            made.append(
                {
                    number: text, day: f"{rates[0].issued_on:%d-%m-%Y}", "val": _rupees(rates[0].total), "pos": state, "rchrg": "N", "inv_typ": "R",
                    "itms": [{"num": row.rate + 1, "itm_det": _amounts(row)} for row in rates],
                }
            )  # fmt: skip
        result.append({"ctin": company, papers: made})
    return result


def _code(row: Row[Any], place: int) -> Json:
    is_service = row.code.startswith("99")
    return {
        "hsn_sc": row.code, "num": place, "desc": "Restaurant service" if is_service else "Packed goods",
        "uqc": "NA" if is_service else "NOS", "qty": 0 if is_service else row.quantity / 1000, **_amounts(row),
    }  # fmt: skip


def _used(row: Row[Any], place: int) -> Json:
    net = row.count - row.cancelled
    return {
        "num": place,
        "from": row.first,
        "to": row.last,
        "totnum": row.count,
        "cancel": row.cancelled,
        "net_issue": net,
    }


def _amounts(row: Row[Any]) -> Json:
    return {
        "rt": row.rate / 100, "txval": _rupees(row.taxable), "camt": _rupees(row.cgst), "samt": _rupees(row.sgst), "csamt": 0,
    }  # fmt: skip


def _rupees(paise: int) -> float:
    """The portal wants rupees. Only the finished file has them, no sum is made with them."""
    return paise / 100
