"""Getting the values for Render and Vercel ready."""

from pathlib import Path

import pytest
from dotenv import dotenv_values
from sqlalchemy.engine import make_url

from kosh.online import prepare
from tests.conftest import SERVER


def write(folder: Path, address: str) -> None:
    (folder / ".env.online").write_text(f"KOSH_ADMIN_DATABASE_URL={address}\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("address", "says"),
    [
        ("", "Fill in KOSH_ADMIN_DATABASE_URL"),
        ("nonsense", "is not right"),
        ("postgresql://postgres.abc:[YOUR-PASSWORD]@aws-0.pooler.supabase.com:5432/postgres", "Put your database password"),
        ("postgresql://postgres:secret@db.abc.supabase.co:5432/postgres", "Session pooler"),
        ("postgresql://postgres.abc:secret@aws-0.pooler.supabase.com:6543/postgres", "Session pooler"),
    ],
)  # fmt: skip
async def test_says_what_is_wrong_with_the_address(tmp_path: Path, address: str, says: str) -> None:
    if address:
        write(tmp_path, address)
    with pytest.raises(SystemExit, match=says) as stop:
        await prepare(tmp_path)
    assert "secret" not in str(stop.value)
    assert (tmp_path / ".env.online").exists()


async def test_makes_the_addresses_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def nothing(*_: str) -> None: ...

    monkeypatch.setattr("kosh.online.make_roles", nothing)
    write(tmp_path, "postgresql://postgres.abc:secret@aws-0.pooler.supabase.com:5432/postgres")
    said = await prepare(tmp_path)
    render = dotenv_values(tmp_path / ".env.render")
    assert str(render["KOSH_DATABASE_URL"]).startswith("postgresql://kosh_app.abc:")
    assert str(render["KOSH_MIGRATE_DATABASE_URL"]).startswith("postgresql://kosh_migrate.abc:")
    assert "secret" not in str(render)
    assert dotenv_values(tmp_path / ".env.vercel")["KOSH_PROXY_SECRET"] == render["KOSH_PROXY_SECRET"]
    assert not any(str(value) in said for value in render.values())
    await prepare(tmp_path)
    assert dotenv_values(tmp_path / ".env.render") == render


async def test_any_password_works_and_a_wrong_address_is_corrected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def note(admin: str, *_: str) -> None:
        asked.append(admin)

    monkeypatch.setattr("kosh.online.make_roles", note)
    # As an earlier version wrote it: the end of the owner's password became part of the host.
    broken = "postgresql://kosh_app.abc:keep-me@cd#1@aws-0.pooler.supabase.com:5432/postgres"
    (tmp_path / ".env.render").write_text(f"KOSH_DATABASE_URL={broken}\n", encoding="utf-8")
    write(tmp_path, "postgresql://postgres.abc:[a:b/@cd#1%]@aws-0.pooler.supabase.com:5432/postgres")
    await prepare(tmp_path)
    admin = make_url(asked[0])
    assert (admin.password, admin.host) == ("a:b/@cd#1%", "aws-0.pooler.supabase.com")
    render = dotenv_values(tmp_path / ".env.render")
    app = "postgresql://kosh_app.abc:keep-me@aws-0.pooler.supabase.com:5432/postgres"
    assert render["KOSH_DATABASE_URL"] == app
    assert "cd" not in str(render["KOSH_MIGRATE_DATABASE_URL"]).partition("@")[2]


@pytest.mark.parametrize(
    ("address", "says"),
    [
        (f"postgresql://postgres:hush-hush@{SERVER}/postgres", "password authentication failed"),
        ("postgresql://postgres:hush-hush@nowhere.invalid:5432/postgres", "was not found"),
        ("postgresql://postgres:hush-hush@127.0.0.1:1/postgres", "did not answer"),
    ],
)
async def test_a_failed_connection_is_one_sentence_and_writes_nothing(tmp_path: Path, address: str, says: str) -> None:
    write(tmp_path, address)
    with pytest.raises(SystemExit, match=says) as stop:
        await prepare(tmp_path)
    assert "hush-hush" not in str(stop.value)
    assert not (tmp_path / ".env.render").exists()
