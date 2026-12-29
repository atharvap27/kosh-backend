"""A till without a connection, as the front end does it: it numbers its changes, works out its bills, and sends them later."""

import hashlib
import hmac
import time
import uuid

from kosh.billing import sums


def _signed(key, parts):
    return hmac.digest(key, "\x1f".join(parts).encode(), "sha256").hex()


class OfflineTill:
    """Everything here is written down only. `send` tells the server."""

    def __init__(self, place, browser, person, copy, dishes):
        self.place, self.browser, self.by = place, browser, person
        self.copy, self.dishes = copy, dishes
        self.line, self.sent = [], 0
        self.last, self.series = copy["last"], [dict(each) for each in copy["series"]]
        self.device = None
        self.at = lambda: round(time.time() * 1000)
        self.day = None

    @classmethod
    async def of(cls, place, browser=None, person=None):
        browser = browser or place.till
        copy = await browser.get("/till/copy")
        till = cls(
            place, browser, person or place.cashier, copy, {each["dish"]["name"]: each for each in copy["dishes"]}
        )
        till.device = (await browser.get("/device"))["id"]
        return till

    def do(self, what, where=None, body=None, numbers=(), approvals=()):
        self.last += 1
        self.line.append(
            {"id": str(uuid.uuid4()), "number": self.last, "at": self.at(), "day": self.day, "by": self.by, "what": what,
             "where": where or {}, "body": body, "numbers": list(numbers), "approvals": list(approvals)}
        )  # fmt: skip
        return self.line[-1]

    def number(self, order, year=0):
        series = self.series[year]
        series["last"] += 1
        return {
            "order": order,
            "year": series["year"],
            "number": series["last"],
            "text": f"{series['before']}{series['last']}",
        }

    def proof(self, person, pin, parts):
        """What the browser works out from a typed PIN."""
        known = next(each for each in self.copy["people"] if each["person"]["id"] == person)
        key = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(known["salt"]), 200_000)
        assert _signed(key, ["device", self.device]) == known["expected"], "this PIN is wrong"
        return _signed(key, [*parts, self.device])

    def agreed(self, action, amount, pin="9876"):
        approval = {"id": str(uuid.uuid4()), "person": self.place.manager, "action": action, "amount": amount}
        return approval | {"proof": self.proof(self.place.manager, pin, [approval["id"], action, str(amount)])}

    # ---------- bills
    def start(self, *names, table=None, numbered=True):
        """An open bill, in the shape that a paper has."""
        bill = {"id": str(uuid.uuid4()), "table": table, "lines": [], "token": None if table else "1"}
        bill["number"] = self.number(bill["id"]) if numbered else None
        own = [bill["number"]] if numbered else []
        if table:
            self.do(
                "seat_guests", {"table": table}, {"id": bill["id"], "guests": 2, "captain": None, "customer": None}, own
            )
        else:
            self.do(
                "start_bill",
                {},
                {"id": bill["id"], "kind": "takeaway", "first": self._choice(bill, names[0]), "token": "1"},
                own,
            )
        for name in names[0 if table else 1 :]:
            self.add(bill, name)
        return bill

    def _choice(self, bill, name, quantity=1):
        dish = self.dishes[name]["dish"]
        line = next(
            (each for each in bill["lines"] if each["code"] == dish["code"] and each["kitchen"] == "not-sent"), None
        )
        if line:
            line["quantity"] += quantity
        else:
            line = {"id": str(uuid.uuid4()), "code": dish["code"], "size": None, "addOns": [], "note": "", "quantity": quantity,
                    "unitPrice": dish["price"], "gst": dish["gst"], "kitchen": "not-sent"}  # fmt: skip
            bill["lines"].append(line)
        return {
            "code": dish["code"],
            "quantity": quantity,
            "line": line["id"],
            "price": dish["price"],
            "gst": dish["gst"],
        }

    def add(self, bill, name, quantity=1):
        self.do("add_dish", {"bill": bill["id"]}, self._choice(bill, name, quantity))

    def cook(self, bill):
        lines, kot = [each for each in bill["lines"] if each["kitchen"] == "not-sent"], str(uuid.uuid4())
        for line in lines:
            line["kitchen"] = "cooking"
        body = {"when": "now", "kot": kot, "lines": [{"lineId": each["id"], "onto": each["id"]} for each in lines]}
        self.do("send_to_kitchen", {"bill": bill["id"]}, body)
        return kot

    def paper(self, bill):
        lines = [sums.Priced(each["unitPrice"], each["quantity"], round(each["gst"] * 100)) for each in bill["lines"]]
        total = sums.totals(lines, sums.Rules("nearest", 0, 500, 4))
        return {
            "kind": "dine-in" if bill["table"] else "takeaway", "tableId": bill["table"], "token": bill["token"], "guests": 2 if bill["table"] else 0,
            "openedAt": self.at(), "lines": bill["lines"], "discount": None, "pointsUsed": 0, "onlineCharge": 0, "customer": None, "company": None,
            "rules": {"rounding": "nearest", "serviceCharge": 0, "serviceChargeGst": 5, "pointsPerRupee": 4},
            "totals": {
                "subtotal": total.subtotal, "discount": 0, "points": 0, "serviceCharge": 0, "onlineCharge": 0, "taxable": total.taxable,
                "taxes": [{"rate": tax.rate / 100, "taxable": tax.taxable, "half": tax.half} for tax in total.taxes],
                "halfTax": total.half_tax, "roundOff": total.round_off, "total": total.total,
            },
        }  # fmt: skip

    def print(self, bill):
        body = {"kind": "bill", "bill": bill["id"], "id": str(uuid.uuid4()), "paper": self.paper(bill)}
        self.do("print_paper", {}, body, [bill["number"]])

    def pay(self, bill, mode="cash", tip=0, **proof):
        paper = self.paper(bill)
        kot = str(uuid.uuid4())
        body = {
            "mode": mode,
            "amount": paper["totals"]["total"],
            "tip": tip,
            "proof": proof,
            "paper": paper,
            "kot": kot,
            "lines": [],
        }
        body["lines"] = [
            {"lineId": each["id"], "onto": each["id"]} for each in bill["lines"] if each["kitchen"] == "not-sent"
        ]
        self.do("record_payment", {"bill": bill["id"]}, body, [bill["number"]])
        return paper["totals"]["total"]

    # ---------- the server
    async def send(self, most=200, oldest=None):
        """The answer of the last request, after everything is there."""
        while True:
            waiting = self.line[self.sent :][:most]
            answer = await self.browser.do(
                "POST",
                "/sync",
                {"now": round(time.time() * 1000), "oldest": oldest or self.line[0]["number"], "commands": waiting},
            )
            self.sent = answer["last"] - self.line[0]["number"] + 1
            if self.sent >= len(self.line):
                return answer

    async def beat(self, waiting=0):
        series = self.series[0]
        body = {
            "now": round(time.time() * 1000),
            "waiting": waiting,
            "waitingBills": waiting,
            "year": series["year"],
            "lastBill": series["last"],
        }
        return await self.browser.do("POST", "/till/heartbeat", body)
