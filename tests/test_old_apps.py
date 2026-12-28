"""Tills keep sending changes from older versions of the app. The server understands them for 90 days.

Each file in `data` holds one example of each kind of change that a version sent. The live tests of the front end
write it when they run with `KOSH_RECORD`. A file may go 90 days after the next version.
"""

import json
from pathlib import Path
from typing import Any

import pytest

import kosh.main  # noqa: F401  (every part of the API says what may wait)
from kosh.api import sync, sync_shapes
from kosh.api.routing import WAITING

VERSIONS = sorted(Path(__file__).with_name("data").glob("till-*.json"))


def changes_of(file: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = json.loads(file.read_text(encoding="utf-8"))
    return found


@pytest.mark.parametrize("file", VERSIONS, ids=lambda file: file.stem)
def test_changes_of_every_version_still_fit(file: Path) -> None:
    for change in changes_of(file):
        command = sync_shapes.Command.model_validate(change)
        if command.what == sync.SIGN_IN:
            sync_shapes.OfflineSignIn.model_validate(command.body)
        else:
            sync._values(WAITING[command.what][1], command)


def test_the_newest_version_covers_everything_a_device_may_send() -> None:
    assert {change["what"] for change in changes_of(VERSIONS[-1])} == {*WAITING, sync.SIGN_IN}
