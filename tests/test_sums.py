"""The server and the apps add bills up alike, to the paisa. The front end's `bill-cases.mjs` writes the cases."""

import json
from pathlib import Path

import pytest

from kosh.billing.sums import Priced, Rules, share_discount, totals

CASES = json.loads(Path(__file__).with_name("bill-cases.json").read_text("utf-8"))


def hundredths(percent: float) -> int:
    return round(percent * 100)


@pytest.mark.parametrize("case", CASES["bills"], ids=lambda case: case["name"])
def test_a_bill_adds_up_as_in_the_apps(case):
    rules, discount = case["rules"], case["discount"] or {"kind": None, "value": 0}
    found = totals(
        [Priced(line["unitPrice"], line["quantity"], hundredths(line["gst"])) for line in case["lines"]],
        Rules(
            rules["rounding"],
            hundredths(rules["serviceCharge"]),
            hundredths(rules["serviceChargeGst"]),
            rules["pointsPerRupee"],
        ),
        discount_kind=discount["kind"],
        discount_value=hundredths(discount["value"]) if discount["kind"] == "percent" else discount["value"],
        points_used=case["pointsUsed"],
        online_charge=case["onlineCharge"],
    )
    wanted = case["totals"]
    assert (found.subtotal, found.discount, found.points, found.service_charge, found.taxable) == (
        wanted["subtotal"], wanted["discount"], wanted["points"], wanted["serviceCharge"], wanted["taxable"],
    )  # fmt: skip
    taxes = [(hundredths(part["rate"]), part["taxable"], part["half"]) for part in wanted["taxes"]]
    assert [(part.rate, part.taxable, part.half) for part in found.taxes] == taxes
    assert (found.half_tax, found.round_off, found.total) == (wanted["cgst"], wanted["roundOff"], wanted["total"])


def test_a_discount_in_rupees_is_shared_as_in_the_apps():
    for case in CASES["splits"]:
        assert share_discount(case["value"], case["subtotals"]) == case["shares"]


def test_the_front_end_has_the_same_cases():
    copy = Path(__file__).parents[2] / "kosh-frontend/shared/src/bill-cases.json"
    if not copy.exists():
        pytest.skip("the front end is not next to this project")
    assert json.loads(copy.read_text("utf-8")) == CASES
