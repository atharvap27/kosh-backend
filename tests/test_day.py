"""Closing the day at the till."""

from tests.conftest import problem


async def test_a_day_from_the_first_bill_to_the_report(place):
    # A captain bills here today, and may not close the day.
    await place.till.sign_in(place.captain, "3456")
    first, second = await place.start("Dal"), await place.start("Naan")
    await place.pay(first, 21000)
    await place.pay(second, 5300, "upi", reference="412345678901")
    assert await place.till.get("/day") == {"open": None, "closed": None}
    allowed = await place.agree("close-day")
    assert (await place.till.ask("POST", "/day/allow", **allowed)).status_code == 204
    day = (await place.till.get("/day"))["open"]
    assert (day["bills"], day["sales"]) == (2, 26300)
    upi = next(mode for mode in day["modes"] if mode["mode"] == "upi")
    assert (upi["amount"], upi["providerAmount"]) == (5300, 0)
    opening = day["cash"]["opening"]
    assert day["cash"]["expected"] == opening + 21000

    await problem(
        await place.till.ask("POST", "/day/cash-out", {"amount": opening + 21001, "whatFor": "Vegetables", "note": ""})
    )
    await place.till.do("POST", "/day/cash-out", {"amount": 5000, "whatFor": "Vegetables", "note": "Market"})
    await problem(await place.till.ask("POST", "/day/close"))
    expected = opening + 16000
    await place.till.do("PUT", "/day/cash-count", {"value": 100, "pieces": expected // 10000 - 1})
    await place.till.do("PUT", "/day/cash-count", {"value": 20, "pieces": 3})
    # ₹100 is missing.
    answer = await problem(await place.till.ask("POST", "/day/close"))
    assert "Say what happened" in answer["detail"]
    await place.till.do("PUT", "/day/cash-reason", {"reason": "Wrong change", "note": ""})
    report = await place.till.do("POST", "/day/close")
    assert (report["number"], report["bills"], report["total"], report["cashDifference"]) == (1, 2, 26300, -10000)
    assert report["closedBy"] == "Pooja Kale"
    assert (await place.till.get("/day"))["closed"]["number"] == 1
    job = await place.till.do("POST", "/prints", {"kind": "z-report", "number": 1})
    assert (await place.till.ask("GET", f"/prints/{job['id']}/file")).content.startswith(b"%PDF")
    # What the manager allowed was for that day only.
    late = await place.till.ask("POST", "/day/cash-out", {"amount": 100, "whatFor": "Tea", "note": ""})
    await problem(late, "not-allowed")
    await place.till.do("POST", "/day/open")


async def test_open_tables_and_unpaid_bills(place):
    walked_out, eating = await place.seat("T1", "Dal"), await place.seat("T2", "Naan")
    await place.paper(walked_out)
    await place.till.ask("POST", "/day/allow", **await place.agree("close-day"))
    opening = (await place.till.get("/day"))["open"]["cash"]["opening"]
    await place.till.do("PUT", "/day/cash-count", {"value": 100, "pieces": opening // 10000})
    refusal = await problem(await place.till.ask("POST", "/day/close"))
    assert "S1" in refusal["detail"]
    path, why = f"/bills/{walked_out['id']}/unpaid", {"reason": "Left without paying"}
    needs = await problem(await place.till.ask("POST", path, why), "needs-approval")
    assert (needs["action"], needs["amount"]) == ("unpaid", 21000)
    agreed = await place.agree("unpaid", walked_out["id"], 21000)
    assert (await place.till.ask("POST", path, why, **agreed)).is_success
    needs = await problem(await place.till.ask("POST", "/day/close"), "needs-approval")
    assert needs["action"] == "open-orders"
    assert (await place.till.ask("POST", "/day/approve-open-orders", **await place.agree("open-orders"))).is_success
    report = await place.till.do("POST", "/day/close")
    # An unpaid bill is still a sale.
    assert (report["total"], report["unpaid"]) == (21000, {"bills": 1, "amount": 21000})
    assert [bill["id"] for bill in await place.till.get("/bills?state=open")] == [eating["id"]]


async def test_every_till_with_cash_is_counted(place):
    other = await place.restaurant.pair()
    await other.sign_in(place.cashier, "1234")
    await place.pay(await place.start("Dal"), 21000)
    day = (await other.get("/day"))["open"]
    assert (day["cash"]["received"], day["cash"]["elsewhere"]) == (0, 21000)
    opening = day["cash"]["opening"]
    await other.do("PUT", "/day/cash-count", {"value": 100, "pieces": opening // 10000})
    needs = await problem(await other.ask("POST", "/day/close"), "needs-approval")
    assert needs["action"] == "without-till"
    agreed = await place.agree("without-till", device=other)
    assert (await other.ask("POST", "/day/close", **agreed)).status_code == 200
