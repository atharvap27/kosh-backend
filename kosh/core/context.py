"""Who is asking, and what has to happen once their change is saved."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid7

from kosh.core import jobs, live
from kosh.core.database import Transaction

# What screens can show. A change names its topics, and only screens that show them load again.
Topic = Literal["devices", "menu", "outlets", "session", "settings", "setup", "staff", "tables"]


@dataclass
class Context:
    """One request or job, inside its transaction."""

    tx: Transaction
    restaurant: UUID | None = None
    outlet: UUID | None = None
    person: UUID | None = None
    user: UUID | None = None
    device: UUID | None = None
    _topics: set[Topic] = field(default_factory=set)
    _jobs: list[tuple[UUID, str]] = field(default_factory=list)

    @property
    def restaurant_id(self) -> UUID:
        if self.restaurant is None:
            raise RuntimeError("Nobody has said which restaurant this is for")
        return self.restaurant

    def changed(self, *topics: Topic) -> None:
        self._topics.update(topics)

    async def later(self, name: str, *, urgent: bool = False, **values: str) -> UUID:
        """Saves a job in this transaction. It starts once the transaction is saved."""
        job = uuid7()
        await jobs.save(self.tx, job, name, values, self.restaurant, urgent=urgent)
        self._jobs.append((job, jobs.queue_of(urgent)))
        return job

    async def after_saving(self) -> None:
        """Neither of these may fail the request: screens also look every 15 seconds, and forgotten jobs are found."""
        if self._topics and self.restaurant:
            topics: Sequence[Topic] = sorted(self._topics)
            await live.tell(self.restaurant, topics)
        for job, queue in self._jobs:
            await jobs.hand_over(job, queue)
