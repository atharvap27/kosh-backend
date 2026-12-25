"""Work for later. The database holds the jobs; Redis only says that there is one, and Celery does them.

Every job may run twice, so each one checks first what is still to do.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from uuid import UUID

import structlog

from kosh.core.database import Database, Transaction

log = structlog.get_logger("kosh")

MOST_TRIES = 5
type Job = Callable[[Database, UUID | None, dict[str, str]], Awaitable[None]]
_jobs: dict[str, Job] = {}


def job(name: str) -> Callable[[Job], Job]:
    def keep(work: Job) -> Job:
        _jobs[name] = work
        return work

    return keep


def queue_of(urgent: bool) -> str:
    return "urgent" if urgent else "normal"


async def save(
    tx: Transaction, job_id: UUID, name: str, values: dict[str, str], restaurant: UUID | None, *, urgent: bool
) -> None:
    await tx.run(
        "insert into core.jobs (id, restaurant_id, name, details, urgent)"
        " values (:id, :restaurant, :name, cast(:details as jsonb), :urgent)",
        id=job_id, restaurant=restaurant, name=name, details=json.dumps(values), urgent=urgent,
    )  # fmt: skip


async def hand_over(job_id: UUID, queue: str) -> None:
    """Tells Celery about a job. If that fails, the clock finds the job a few seconds later."""
    from kosh.worker import run_job  # The worker imports every module, so it cannot be imported at the top.

    try:
        await asyncio.wait_for(asyncio.to_thread(run_job.apply_async, (str(job_id),), queue=queue), 3)
    except Exception as error:  # Any broker trouble. The job itself is safe in the database.
        log.warning("job waits for the clock", job=str(job_id), reason=type(error).__name__)


async def do(database: Database, job_id: UUID) -> None:
    async with database.transaction() as tx:
        row = await tx.one("select * from core.take_job(:id)", id=job_id)
    if row is None:
        return  # Someone else has it, or it is done.
    state, problem = "done", ""
    try:
        await _jobs[row.name](database, row.restaurant_id, row.details)
    except Exception as error:
        gave_up = row.tries >= MOST_TRIES
        log.error("job failed", job=row.name, tries=row.tries, gave_up=gave_up, exc_info=error)
        state, problem = ("failed" if gave_up else "waiting"), type(error).__name__
    async with database.transaction(row.restaurant_id) as tx:
        await tx.run(
            "update core.jobs set state = :state, problem = nullif(:problem, ''), taken_until = null,"
            " run_at = now() + make_interval(secs => 15 * tries), done_at = case when :state = 'done' then now() end"
            " where id = :id",
            state=state, problem=problem, id=job_id,
        )  # fmt: skip


async def hand_over_forgotten(database: Database) -> int:
    """For the clock: jobs that were saved but never started, or whose worker died."""
    async with database.transaction() as tx:
        rows = await tx.all("select * from core.due_jobs()")
    for row in rows:
        await hand_over(row.id, queue_of(row.urgent))
    return len(rows)
