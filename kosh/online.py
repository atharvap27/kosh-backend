"""Gets everything ready for Render and Vercel, so that nobody has to make up a password or type an address."""

import secrets
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from kosh.core.roles import make_roles

QUESTION = """\
# Kosh reads this file once, on this laptop. Never share it, and never put it into Git.
#
# In Supabase, open the project "kosh", then: Connect, Session pooler, copy the address.
# Put your database password where it says [YOUR-PASSWORD].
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
    app = known.get("KOSH_DATABASE_URL") or _address(admin, "kosh_app")
    migrate = known.get("KOSH_MIGRATE_DATABASE_URL") or _address(admin, "kosh_migrate")
    proxy_secret = known.get("KOSH_PROXY_SECRET") or secrets.token_urlsafe(32)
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
    await make_roles(admin.render_as_string(hide_password=False), app, migrate)
    return "The database is ready. The values for Render are in .env.render, the one for Vercel is in .env.vercel."


def _admin_address(address: str) -> URL:
    if not address:
        raise SystemExit("Fill in KOSH_ADMIN_DATABASE_URL in .env.online, then run this again.")
    try:
        url = make_url(address)
    except ArgumentError, ValueError:
        # Without the details, because they would show the address.
        raise SystemExit(
            "The address in .env.online is not right. A password with only letters and digits works best."
        ) from None
    if not url.password or "YOUR-PASSWORD" in str(url.password):
        raise SystemExit("Put your database password into the address in .env.online.")
    host = url.host or ""
    if host.endswith((".supabase.co", ".supabase.com")) and (".pooler." not in host or url.port != 5432):
        raise SystemExit('Copy the "Session pooler" address from Supabase. It has "pooler" in it and the port 5432.')
    return url


def _address(admin: URL, role: str) -> str:
    # Supabase's pooler wants "role.project".
    project = (admin.username or "").partition(".")[2]
    username = f"{role}.{project}" if project else role
    return admin.set(username=username, password=secrets.token_urlsafe(32), query={}).render_as_string(
        hide_password=False
    )
