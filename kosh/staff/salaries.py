"""Where the pay of each person goes. Only the owner sees it, the database holds it encrypted, and it never goes to the AI."""

import json
import re
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

import httpx
import structlog

from kosh.core.context import Context
from kosh.core.problems import refused
from kosh.core.secrets import seal, unseal
from kosh.settings import get_settings

log = structlog.get_logger("kosh")
type Way = Literal["bank", "upi", "cash"]
# Razorpay's free list of all branches in India. It gets only the code of the branch, never the account.
BRANCHES = "https://ifsc.razorpay.com/"
WAITS_FOR = 4


@dataclass(frozen=True)
class SalaryAccount:
    way: Way
    account: str = ""
    ifsc: str = ""
    upi_id: str = ""


async def accounts(context: Context, person: UUID | None = None) -> dict[UUID, SalaryAccount]:
    """Of everyone, or of one person. Those whom nobody asked yet are missing."""
    rows = await context.tx.all(
        "select person_id, way, sealed from staff.salary_accounts where person_id = coalesce(:person, person_id)",
        person=person,
    )
    found = {}
    for row in rows:
        opened = unseal(row.sealed, *_about(context, row.person_id)) if row.sealed else "{}"
        if opened is None:
            log.error("a salary account cannot be read. Did KOSH_SECRET_KEY change?", person=str(row.person_id))
            continue
        found[row.person_id] = SalaryAccount(row.way, **json.loads(opened))
    return found


async def save(context: Context, person: UUID, wanted: SalaryAccount) -> bool:
    """Whether anything changed. Empty fields take away what was there."""
    if wanted.way == "bank" and bool(wanted.account) != bool(wanted.ifsc):
        raise refused("Enter the account number and the IFSC code, or neither.")
    if (await accounts(context, person)).get(person) == wanted:
        return False
    numbers = {
        name: getattr(wanted, name) for name in {"bank": ("account", "ifsc"), "upi": ("upi_id",)}.get(wanted.way, ())
    }
    if numbers and not any(numbers.values()):
        gone = "delete from staff.salary_accounts where person_id = :person"
        return bool(await context.tx.run(gone, person=person))
    await context.tx.run(
        "insert into staff.salary_accounts (person_id, restaurant_id, way, sealed) values (:person, :restaurant, :way, :sealed)"
        " on conflict (person_id) do update set way = excluded.way, sealed = excluded.sealed, saved_at = now()",
        person=person, restaurant=context.restaurant_id, way=wanted.way,
        sealed=seal(json.dumps(numbers), *_about(context, person)) if numbers else None,
    )  # fmt: skip
    return True


def _about(context: Context, person: UUID) -> tuple[str, str, str]:
    return "salary", str(context.restaurant_id), str(person)


async def branch(ifsc: str) -> str | None:
    """Such as "HDFC Bank, Koregaon Park", to compare with the cheque. None if nobody knows it now."""
    if get_settings().simulated_payments:
        return "Test Bank, Test Branch"
    try:
        async with httpx.AsyncClient(timeout=WAITS_FOR) as client:
            answer = await client.get(BRANCHES + ifsc)
        if answer.is_error:
            return None
        said = answer.json()
        name = f"{said['BANK']}, {str(said['BRANCH']).title()}"
    except httpx.HTTPError, ValueError, KeyError, TypeError:
        return None
    return re.sub(r"\s+", " ", name)[:100]
