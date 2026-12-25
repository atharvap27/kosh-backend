"""Getting the values for Render and Vercel ready."""

from pathlib import Path

import pytest
from dotenv import dotenv_values

from kosh.online import prepare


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
