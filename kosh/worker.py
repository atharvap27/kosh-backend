"""Celery. `celery -A kosh.worker worker -B` starts the worker with the clock inside, so there is only ever one clock."""

import asyncio
from uuid import UUID

from celery import Celery

from kosh.assistant import asking, writing  # noqa: F401 - bring their jobs
from kosh.assistant.ideas import looking
from kosh.core import jobs
from kosh.core.database import Database
from kosh.core.logs import set_up_logs
from kosh.counter import offers, online, paying
from kosh.customers import points
from kosh.identity import codes
from kosh.menu import importing  # noqa: F401 - brings its job
from kosh.payments import refunds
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
        "old codes": {"task": "kosh.forget_old", "schedule": 6 * 3600, "options": {"queue": "normal"}},
    },
)


def _database() -> Database:
    # Each task has its own event loop, so nothing may stay open after it.
    return Database(get_settings().database_url.get_secret_value(), connections=0)


@celery.task(name="kosh.run_job")
def run_job(job: str) -> None:
    asyncio.run(jobs.do(_database(), UUID(job)))


@celery.task(name="kosh.hand_over_forgotten")
def hand_over_forgotten() -> None:
    asyncio.run(jobs.hand_over_forgotten(_database()))


@celery.task(name="kosh.look_at_payments")
def look_at_payments() -> None:
    asyncio.run(paying.look_at_waiting(_database()))


@celery.task(name="kosh.look_at_orders")
def look_at_orders() -> None:
    asyncio.run(online.give_up(_database()))


@celery.task(name="kosh.look_at_refunds")
def look_at_refunds() -> None:
    asyncio.run(refunds.look_at_open(_database()))


@celery.task(name="kosh.look_at_posts")
def look_at_posts() -> None:
    asyncio.run(offers.look_at_posts(_database()))


@celery.task(name="kosh.let_points_run_out")
def let_points_run_out() -> None:
    asyncio.run(points.let_run_out(_database()))


@celery.task(name="kosh.look_for_ideas")
def look_for_ideas() -> None:
    asyncio.run(looking.look_everywhere(_database()))


@celery.task(name="kosh.forget_old")
def forget_old() -> None:
    asyncio.run(codes.forget_old(_database()))
