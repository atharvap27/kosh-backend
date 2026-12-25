"""Makes the two database roles. The admin of the database runs this once, and may run it again."""

from sqlalchemy.engine import URL, make_url

from kosh.core.database import make_engine


async def make_roles(admin: str, app: str, migrate: str) -> None:
    """The names and passwords are those in the two addresses."""
    engine = make_engine(admin, connections=0)
    async with engine.begin() as connection:
        for address, rights in ((app, "nobypassrls"), (migrate, "bypassrls")):
            role, password = _role_and_password(make_url(address))
            known = (await connection.exec_driver_sql("select 1 from pg_roles where rolname = $1", (role,))).scalar()
            quoted = "'" + password.replace("'", "''") + "'"
            # A new role has no other rights. Only a superuser may even mention some of them, and Supabase gives us none.
            await connection.exec_driver_sql(
                f"{'alter' if known else 'create'} role {role} login {rights} password {quoted}"
            )
        owner = _role_and_password(make_url(migrate))[0]
        database = make_url(admin).database
        await connection.exec_driver_sql(f'grant create, connect on database "{database}" to {owner}')
        await connection.exec_driver_sql("revoke create on schema public from public")
    await engine.dispose()


def _role_and_password(url: URL) -> tuple[str, str]:
    # Supabase's pooler wants "role.project".
    role = (url.username or "").split(".")[0]
    if role not in ("kosh_app", "kosh_migrate"):
        raise SystemExit("KOSH_DATABASE_URL must use kosh_app, and KOSH_MIGRATE_DATABASE_URL must use kosh_migrate")
    if not url.password:
        raise SystemExit("One of the database addresses has no password")
    return role, str(url.password)
