"""Celery. `celery -A kosh.worker worker -B` starts the worker with the clock inside, so there is only ever one clock."""

import asyncio
from collections.abc import Coroutine
from typing import Any
from uuid import UUID

from celery import Celery

from kosh.assistant import advice, asking, cooking, photographing, posting, winning, writing  # noqa: F401 - bring their jobs
from kosh.assistant.ideas import looking
from kosh.core import jobs
from kosh.core.database import Database
from kosh.core.logs import set_up_logs
from kosh.core.redis import close_redis
from kosh.counter import catching_up, forgetting, offers, online, paying
from kosh.customers import points
from kosh.identity import codes
from kosh.menu import importing  # noqa: F401 - brings its job
from kosh.payments import refunds
from kosh.promote import instagram
from kosh.settings import get_settings

set_up_logs()
celery = Celery("kosh", broker=get_settings().redis_url.get_secret_value())
celery.conf.update(
    task_ignore_result=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    worker_hijack_root_logger=False,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"queue_order_strategy": "priority", "socket_connect_timeout": 2, "max_retries": 1},
    timezone="Asia/Kolkata",
    beat_schedule={
        "forgotten jobs": {
            "task": "kosh.hand_over_forgotten",
            "schedule": 10,
            "options": {"queue": "urgent", "expires": 9},
        },
        "waiting payments": {
            "task": "kosh.look_at_payments",
            "schedule": 30,
            "options": {"queue": "urgent", "expires": 25},
        },
        "unanswered orders": {
            "task": "kosh.look_at_orders",
            "schedule": 20,
            "options": {"queue": "urgent", "expires": 15},
        },
        "refunds on their way": {
            "task": "kosh.look_at_refunds",
            "schedule": 60,
            "options": {"queue": "normal", "expires": 50},
        },
        "scheduled posts": {
            "task": "kosh.look_at_posts",
            "schedule": 30,
            "options": {"queue": "normal", "expires": 25},
        },
        # Often, because a free server is not awake every night.
        "old points": {
            "task": "kosh.let_points_run_out",
            "schedule": 600,
            "options": {"queue": "normal", "expires": 500},
        },
        "new ideas": {
            "task": "kosh.look_for_ideas",
            "schedule": 600,
            "options": {"queue": "normal", "expires": 500},
        },
        "silent tills": {
            "task": "kosh.look_at_silent_tills",
            "schedule": 900,
            "options": {"queue": "normal", "expires": 800},
        },
        # From here on by the hour, for the same reason.
        "instagram keys": {"task": "kosh.renew_instagram", "schedule": 3600, "options": {"queue": "normal"}},
        "what is too old": {"task": "kosh.forget_old", "schedule": 3600, "options": {"queue": "normal"}},
    },
)


def _do(work: Coroutine[Any, Any, object]) -> None:
    """Each task has its own event loop, so nothing may stay open after it."""

    async def and_close() -> None:
        try:
            await work
        finally:
            await close_redis()

    asyncio.run(and_close())


def _database() -> Database:
    return Database(get_settings().database_url.get_secret_value(), connections=0)


@celery.task(name="kosh.run_job")
def run_job(job: str) -> None:
    _do(jobs.do(_database(), UUID(job)))


@celery.task(name="kosh.hand_over_forgotten")
def hand_over_forgotten() -> None:
    _do(jobs.hand_over_forgotten(_database()))


@celery.task(name="kosh.look_at_payments")
def look_at_payments() -> None:
    _do(paying.look_at_waiting(_database()))


@celery.task(name="kosh.look_at_orders")
def look_at_orders() -> None:
    _do(online.give_up(_database()))


@celery.task(name="kosh.look_at_refunds")
def look_at_refunds() -> None:
    _do(refunds.look_at_open(_database()))


@celery.task(name="kosh.look_at_posts")
def look_at_posts() -> None:
    _do(offers.look_at_posts(_database()))


@celery.task(name="kosh.let_points_run_out")
def let_points_run_out() -> None:
    _do(points.let_run_out(_database()))


@celery.task(name="kosh.look_for_ideas")
def look_for_ideas() -> None:
    _do(looking.look_everywhere(_database()))


@celery.task(name="kosh.look_at_silent_tills")
def look_at_silent_tills() -> None:
    _do(catching_up.look_at_silent(_database()))


@celery.task(name="kosh.renew_instagram")
def renew_instagram() -> None:
    _do(instagram.renew(_database()))


@celery.task(name="kosh.forget_old")
def forget_old() -> None:
    _do(_forget_old(_database()))


async def _forget_old(database: Database) -> None:
    await codes.forget_old(database)
    await forgetting.forget_old(database)
