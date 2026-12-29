"""How many busy restaurants one server can hold.

    docker compose -p kosh-test -f compose.yaml -f compose.test.yaml up --build --wait
    uv run python -m evaluations.load [outlets] [bills a minute at each] [seconds]
    docker compose -p kosh-test -f compose.yaml -f compose.test.yaml down --volumes

Each outlet has a till, a captain's phone and a kitchen screen. They listen for news and load again what changed, as the apps
do. Every bill is a table with three dishes: ordered, cooked, served, printed and paid.
"""

import asyncio
import json
import re
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from statistics import median, quantiles
from typing import Any

import httpx
import websockets
from websockets.typing import Origin

SERVER = "127.0.0.1:5190"
TABLES = 12
# What a screen shows, so what it loads again after news.
SHOWS = {
    "Counter": {
        "/bills?state=open": {"bills"},
        "/bills?state=held": {"bills"},
        "/bills?state=completed": {"bills"},
        "/tables": {"tables", "bills"},
        "/orders/incoming": {"orders"},
    },
    "Captain": {"/bills?state=open": {"bills"}, "/tables": {"tables", "bills"}, "/kitchen/tickets": {"kitchen"}},
    "Kitchen": {"/kitchen/tickets": {"kitchen"}},
}
took: dict[str, list[float]] = defaultdict(list)
wrong: Counter[str] = Counter()


class Refused(Exception):
    """The server said no. It is counted already."""


class Device:
    def __init__(self, app: str, address: str) -> None:
        self.shows = SHOWS.get(app, {})
        # The way that Vercel passes requests on. Each restaurant has an internet address of its own.
        headers = {
            "X-Kosh-App": {"Counter": "counter", "Office": "office"}.get(app, "kitchen"),
            "X-Kosh-Proxy": "only-for-tests",
            "X-Forwarded-For": address,
        }
        self.http = httpx.AsyncClient(base_url=f"http://{SERVER}/api", headers=headers, timeout=30)
        self.known: set[str] = set()

    async def ask(self, method: str, path: str, body: Any = None) -> Any:
        """Ends the bill if it goes wrong, after counting it."""
        name = f"{method} {re.sub(r'[0-9a-f-]{36}|/T[0-9]+', '*', path)}"
        key = str(uuid.uuid4())
        self.known.add(key)
        start = time.perf_counter()
        answer = await self.http.request(method, path, json=body, headers={"Idempotency-Key": key})
        took[name].append(time.perf_counter() - start)
        if not answer.is_success:
            wrong[f"{name}: {answer.status_code} {answer.text[:120]}"] += 1
            raise Refused(answer.text)
        return answer.json() if answer.content else None

    async def listen(self) -> None:
        ticket = await self.ask("POST", "/live/ticket")
        async with websockets.connect(f"ws://{SERVER}/api/live", origin=Origin(f"http://{SERVER}")) as socket:
            await socket.send(ticket["ticket"])
            waiting: set[str] = set()
            loading: asyncio.Task[None] | None = None

            async def load() -> None:
                while waiting:
                    paths = sorted(waiting)
                    waiting.clear()
                    await asyncio.gather(*(self.ask("GET", path) for path in paths), return_exceptions=True)

            async for message in socket:
                news = json.loads(message)
                waiting |= {path for path, topics in self.shows.items() if topics & set(news["topics"])}
                if waiting and (loading is None or loading.done()):
                    loading = asyncio.create_task(load())


def code_for(mobile: str) -> str:
    command = ["docker", "compose", "-p", "kosh-test", "logs", "worker", "--no-log-prefix", "--since", "60s"]
    log = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=True)  # noqa: S603
    found = re.search(
        r"(\d{6}) is your Kosh code", text := (log.stdout + log.stderr).split(f"+91 {mobile[:5]} {mobile[5:]}")[-1]
    )
    if found is None:
        raise RuntimeError(f"no code yet: {text[:100]}")
    return found[1]


class Outlet:
    async def open(self, number: int) -> None:
        address = f"10.1.{uuid.uuid4().int % 256}.{number}"
        office = Device("Office", address)
        mobile = f"9{uuid.uuid4().int % 10**9:09d}"
        await office.ask("POST", "/office/registrations", {"owner": "Asha Rao", "restaurant": f"Load {number}", "city": "Pune", "mobile": mobile})  # fmt: skip
        for _ in range(20):
            await asyncio.sleep(0.5)
            try:
                code = await asyncio.to_thread(code_for, mobile)
                break
            except RuntimeError:
                continue
        await office.ask("POST", "/office/session", {"code": code})
        await office.ask(
            "PUT", "/setup/areas", [{"id": str(uuid.uuid4()), "name": "Hall", "letter": "T", "tables": TABLES}]
        )
        for name, price in (("Dal", 20000), ("Naan", 5000), ("Lassi", 8000)):
            await office.ask("POST", "/setup/dishes", {"id": str(uuid.uuid4()), "name": name, "category": "Food", "price": price, "food": "veg"})  # fmt: skip
        self.devices = {}
        for app, role in (("Counter", "Cashier"), ("Captain", "Captain"), ("Kitchen", "Head chef")):
            person = str(uuid.uuid4())
            pin = str(1000 + uuid.uuid4().int % 9000)
            await office.ask("PUT", f"/people/{person}", {"name": role, "role": role, "mobile": "", "pin": pin})
            await office.ask("POST", "/pairing-code")
            await office.ask("PUT", "/pairing-code/app", {"app": app})
            device = self.devices[app] = Device(app, address)
            await device.ask("POST", "/device/pair", {"code": (await office.ask("GET", "/pairing-code"))["code"], "type": "Windows"})  # fmt: skip
            signed_in = await device.ask("POST", f"/{'till' if app == 'Counter' else 'kitchen'}/session", {"person": person, "pin": pin})  # fmt: skip
            device.http.headers["X-Kosh-Session"] = signed_in["key"]
        self.dishes = [dish["code"] for dish in await self.devices["Counter"].ask("GET", "/menu")]

    async def bill(self, table: int) -> None:
        till, captain, kitchen = (self.devices[app] for app in ("Counter", "Captain", "Kitchen"))
        bill = await captain.ask("POST", f"/tables/T{table}/seat", {"id": str(uuid.uuid4()), "guests": 2, "captain": None, "customer": None})  # fmt: skip
        path = f"/bills/{bill['id']}"
        for dish in self.dishes:
            bill = await captain.ask("POST", f"{path}/lines", {"code": dish})
            await asyncio.sleep(0.5)
        kot = (await captain.ask("POST", f"{path}/kots", {}))["number"]
        await asyncio.sleep(1)
        cooked = next(each for each in await kitchen.ask("GET", "/kitchen/tickets") if each["kot"] == kot)
        ready = [{"kot": kot, "lineId": each["id"]} for each in cooked["lines"]]
        await kitchen.ask("POST", "/kitchen/lines/ready", {"lines": ready})
        await asyncio.sleep(1)
        served = [{"billId": bill["id"], "lineId": each["id"]} for each in bill["lines"]]
        await captain.ask("POST", "/kitchen/lines/served", {"lines": served})
        await till.ask("POST", "/prints", {"kind": "bill", "bill": bill["id"]})
        await asyncio.sleep(1)
        await till.ask("POST", f"{path}/payments", {"mode": "cash", "amount": 33000, "proof": {}, "request": None})

    async def work(self, bills: float, until: float, start: float) -> int:
        """A new table starts on time, also if the ones before it are slow."""
        running: list[asyncio.Task[None]] = []
        await asyncio.sleep(start)
        while time.monotonic() < until:
            running.append(asyncio.create_task(self.bill(1 + len(running) % TABLES)))
            await asyncio.sleep(60 / bills)
        done = await asyncio.gather(*running, return_exceptions=True)
        for each in done:
            if each is not None and not isinstance(each, Refused):
                wrong[repr(each)] += 1
        return done.count(None)


def line(name: str, times: list[float]) -> str:
    slow = quantiles(times, n=20)[-1] if len(times) > 1 else times[0]
    return f"{len(times):6}  {median(times) * 1000:6.0f}  {slow * 1000:6.0f}  {max(times) * 1000:6.0f}  {name}"


async def main(outlets: int = 20, bills: float = 5, seconds: int = 60) -> None:
    places = [Outlet() for _ in range(outlets)]
    for first in range(0, outlets, 5):
        await asyncio.gather(
            *(place.open(first + number + 1) for number, place in enumerate(places[first : first + 5]))
        )
    print("All outlets are open.", flush=True)
    took.clear()
    listening = [asyncio.create_task(device.listen()) for place in places for device in place.devices.values()]
    await asyncio.sleep(2)
    start = time.monotonic()
    paid = await asyncio.gather(
        *(place.work(bills, start + seconds, number * 60 / bills / outlets) for number, place in enumerate(places))
    )
    spent = time.monotonic() - start
    for task in listening:
        task.cancel()
    every = [each for times in took.values() for each in times]
    print(f"{outlets} outlets, {bills:g} bills a minute at each, {spent:.0f} s: {sum(paid)} bills paid,")
    print(
        f"{len(every)} requests, {len(every) / spent:.0f} a second, {60 * len(every) / spent / outlets:.0f} a minute from each outlet"
    )
    print(" times  middle  slow5%  longest  (ms)")
    print(line("everything", every))
    for name, times in sorted(took.items(), key=lambda each: -len(each[1])):
        print(line(name, times))
    for problem, count in wrong.most_common(10):
        print(f"WRONG {count} times: {problem}")


if __name__ == "__main__":
    asyncio.run(main(*(int(each) for each in sys.argv[1:])))
