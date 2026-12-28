"""Who is asking, and what has to happen once their change is saved."""

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid7

from kosh.core import jobs, live
from kosh.core.database import Transaction

# What screens can show. A change names its topics, and only screens that show them load again.
Topic = Literal[
    "bills", "conversations", "customers", "day", "devices", "ideas", "kitchen", "menu", "menu-import", "office", "orders", "outlets", "promote",
    "session", "settings", "setup", "staff", "stock", "tables", "waiter",
]  # fmt: skip


@dataclass
class Context:
    """One request or job, inside its transaction."""

    tx: Transaction
    restaurant: UUID | None = None
    outlet: UUID | None = None
    person: UUID | None = None
    user: UUID | None = None
    # In the Back office: the owner, not a manager.
    is_owner: bool = False
    device: UUID | None = None
    # What the device is for: Counter, Kitchen or Captain.
    app: str | None = None
    # A guest's phone: its visit at a table, or the digest of its key on the pickup website.
    visit: UUID | None = None
    phone: bytes | None = None
    # A manager's yes that came with this request.
    approval: UUID | None = None
    # The ID of the change that is being made.
    command: UUID | None = None
    _topics: set[Topic] = field(default_factory=set)
    _jobs: list[tuple[UUID, str]] = field(default_factory=list)

    @property
    def restaurant_id(self) -> UUID:
        if self.restaurant is None:
            raise RuntimeError("Nobody has said which restaurant this is for")
        return self.restaurant

    @property
    def outlet_id(self) -> UUID:
        if self.outlet is None:
            raise RuntimeError("Nobody has said which outlet this is for")
        return self.outlet

    @property
    def person_id(self) -> UUID:
        if self.person is None:
            raise RuntimeError("Nobody is signed in")
        return self.person

    @property
    def till(self) -> UUID | None:
        """The device, if it is a till. Captains use the server's bill numbers and a till's drawer."""
        return self.device if self.app == "Counter" else None

    def changed(self, *topics: Topic) -> None:
        self._topics.update(topics)

    @property
    def topics(self) -> list[Topic]:
        return sorted(self._topics)

    async def later(self, name: str, *, urgent: bool = False, **values: str) -> UUID:
        """Saves a job in this transaction. It starts once the transaction is saved."""
        job = uuid7()
        await jobs.save(self.tx, job, name, values, self.restaurant, urgent=urgent)
        self._jobs.append((job, jobs.queue_of(urgent)))
        return job

    async def after_saving(self) -> None:
        """Neither of these may fail the request: screens also look every 15 seconds, and forgotten jobs are found."""
        if self._topics and self.restaurant:
            await live.tell(self.restaurant, self.topics, self.command)
        for job, queue in self._jobs:
            await jobs.hand_over(job, queue)
