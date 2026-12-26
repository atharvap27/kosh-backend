"""Gets everything ready for Render and Vercel, so that nobody has to make up a password or type an address."""

import re
import secrets
import socket
from pathlib import Path

from asyncpg import PostgresError
from dotenv import dotenv_values
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError

from kosh.core.roles import make_roles

QUESTION = """\
# Kosh reads this file once, on this laptop. Never share it, and never put it into Git.
#
# In Supabase, open the project "kosh", then: Connect, Session pooler, copy the address.
# Put your database password where it says [YOUR-PASSWORD], without the brackets.
KOSH_ADMIN_DATABASE_URL=
"""


async def prepare(folder: Path) -> str:
    asked = folder / ".env.online"
    if not asked.exists():
        asked.write_text(QUESTION, encoding="utf-8")
    admin = _admin_address(dotenv_values(asked, interpolate=False).get("KOSH_ADMIN_DATABASE_URL") or "")

    # Running this again keeps the passwords that Render already has.
    render = folder / ".env.render"
    known = dotenv_values(render, interpolate=False) if render.exists() else {}
    app = _address(admin, "kosh_app", known.get("KOSH_DATABASE_URL"))
    migrate = _address(admin, "kosh_migrate", known.get("KOSH_MIGRATE_DATABASE_URL"))
    proxy_secret = known.get("KOSH_PROXY_SECRET") or secrets.token_urlsafe(32)
    try:
        await make_roles(admin.render_as_string(hide_password=False), app, migrate)
    except socket.gaierror:
        raise SystemExit(
            "This address was not found on the internet. Copy the Session pooler address from Supabase again."
        ) from None
    except (DBAPIError, PostgresError) as error:
        reason = str(error.orig if isinstance(error, DBAPIError) else error).splitlines()[0]
        raise SystemExit(f"Supabase refused: {reason}\nMost often the password in .env.online is wrong.") from None
    except OSError:
        raise SystemExit("Supabase did not answer. Check your internet, then try again.") from None

    render.write_text(
        "# For Render. It asks for each of these when you create the Blueprint.\n"
        f"KOSH_DATABASE_URL={app}\nKOSH_MIGRATE_DATABASE_URL={migrate}\nKOSH_PROXY_SECRET={proxy_secret}\n",
        encoding="utf-8",
    )
    (folder / ".env.vercel").write_text(
        "# For the live project on Vercel: Settings, Environment Variables.\n"
        f"KOSH_PROXY_SECRET={proxy_secret}\n",
        encoding="utf-8",
    )  # fmt: skip
    return "The database is ready. The values for Render are in .env.render, the one for Vercel is in .env.vercel."


def _admin_address(address: str) -> URL:
    if not address:
        raise SystemExit("Fill in KOSH_ADMIN_DATABASE_URL in .env.online, then run this again.")
    # The password stands there as it is, so it may contain "@", "/" or "#". The last "@" is the one before the host.
    parts = re.fullmatch(r"postgres(?:ql)?://([^:]+):(.*)@([^@:/]+):(\d+)/([^?]+)(?:\?.*)?", address.strip())
    if parts is None:
        # Without the details, because they would show the password.
        raise SystemExit("The address in .env.online is not right. Copy the Session pooler address again.")
    username, password, host, port, database = parts.groups()
    if password.startswith("[") and password.endswith("]"):
        password = password[1:-1]
    if password in ("", "YOUR-PASSWORD"):
        raise SystemExit("Put your database password into the address in .env.online.")
    if host.endswith((".supabase.co", ".supabase.com")) and (".pooler." not in host or port != "5432"):
        raise SystemExit('Copy the "Session pooler" address from Supabase. It has "pooler" in it and the port 5432.')
    return URL.create("postgresql", username, password, host, int(port), database)


def _address(admin: URL, role: str, before: str | None) -> str:
    # Supabase's pooler wants "role.project".
    project = (admin.username or "").partition(".")[2]
    username = f"{role}.{project}" if project else role
    password = (make_url(before).password if before else None) or secrets.token_urlsafe(32)
    return admin.set(username=username, password=str(password)).render_as_string(hide_password=False)
