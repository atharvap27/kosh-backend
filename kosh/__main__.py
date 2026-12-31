"""Commands: `python -m kosh <command>`."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from pydantic import ValidationError

from kosh.settings import Settings, get_settings

NEEDED_FOR = {
    "database_url": "the database",
    "migrate_database_url": "changing the database and backups",
    "admin_database_url": "making the two database roles (once)",
    "secret_key": "protecting codes",
    "redis_url": "live updates and background work",
    "allowed_origins": "the web address of the apps (online only)",
    "live_url": "live updates (online only)",
    "public_url": "table QR codes, if phones need another address",
    "proxy_secret": "knowing visitors' addresses (online only)",
    "messages": "console or meta",
    "meta_token": "WhatsApp",
    "meta_phone_number_id": "WhatsApp",
    "meta_code_template": "WhatsApp",
    "razorpay_key_id": "test payments, starts with rzp_test_",
    "razorpay_key_secret": "test payments",
    "razorpay_webhook_secret": "test payments (online only)",
    "live_payments": "real money with live keys of a restaurant, while the rest is for trying out",
    "supabase_url": "photos of dishes (online only)",
    "supabase_secret_key": "photos of dishes (online only), starts with sb_secret_",
    "gemini_key": "reading menus, Ask Kosh, ideas and posts",
    "gemini_model": "another model than gemini-3.5-flash-lite",
    "gemini_thinker": "another better model than gemini-3.8-flash",
    "cloudflare_account_id": "photos of dishes that Kosh makes",
    "cloudflare_token": "photos of dishes that Kosh makes",
    "instagram_app_id": "posting to Instagram",
    "instagram_app_secret": "posting to Instagram",
    "pickup_outlet": "another demo restaurant for the test keys",
    "demo_owner_mobile": "signing in to the demo restaurant",
}


def check_settings() -> None:
    """Says "set" or "missing", never the value."""
    for name, purpose in NEEDED_FOR.items():
        print(
            f"  {'set    ' if os.environ.get(f'KOSH_{name.upper()}') else 'missing'}  KOSH_{name.upper():24} {purpose}"
        )
    try:
        settings = get_settings()
    except ValidationError as error:
        for each in error.errors(include_input=False, include_url=False, include_context=False):
            print("  problem:", ".".join(str(part) for part in each["loc"]), each["msg"])
        sys.exit(1)
    print(
        f"\n  Place: {settings.place}. Messages: {settings.messages}. Payments: {settings.payments}. Files: {settings.files}. AI: {settings.ai}. Photos by Kosh: {settings.pictures}. Instagram: {settings.instagram}."
    )
    if settings.sample_data_only:
        print("  Only sample data may be in this database.")
        if settings.live_payments:
            print("  Restaurants can connect live Razorpay keys. Then real money moves.")
    if settings.ai == "gemini":
        print("  Google may read what goes to a free Gemini key, so never use it with data of real customers.")


def make_roles() -> None:
    from kosh.core.roles import make_roles as make

    settings = get_settings()
    admin = os.environ.get("KOSH_ADMIN_DATABASE_URL")
    if not admin:
        print("KOSH_ADMIN_DATABASE_URL is missing, so the roles stay as they are.")
        return
    asyncio.run(make(admin, settings.database_url.get_secret_value(), _migrate_address(settings)))
    print("The roles kosh_app and kosh_migrate are ready.")


def migrate() -> None:
    from alembic import command
    from alembic.config import Config

    config = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    config.attributes["address"] = _migrate_address(get_settings())
    command.upgrade(config, "head")
    print("The database is up to date.")


def _migrate_address(settings: Settings) -> str:
    if settings.migrate_database_url is None:
        sys.exit("KOSH_MIGRATE_DATABASE_URL is missing")
    return settings.migrate_database_url.get_secret_value()


def load_demo() -> None:
    from kosh.core.database import know_sizes
    from kosh.demo.load import load

    settings = get_settings()
    print(asyncio.run(load(settings)))
    asyncio.run(know_sizes(_migrate_address(settings)))


def prepare_online() -> None:
    from kosh.online import prepare

    print(asyncio.run(prepare(Path.cwd())))


def openapi() -> None:
    from kosh.main import app

    print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))


COMMANDS = {
    "check-settings": check_settings,
    "make-roles": make_roles,
    "migrate": migrate,
    "load-demo": load_demo,
    "prepare-online": prepare_online,
    "openapi": openapi,
}

if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m kosh")
    parser.add_argument("command", nargs="+", choices=COMMANDS, help="One or more, done in this order")
    for name in parser.parse_args().command:
        COMMANDS[name]()
