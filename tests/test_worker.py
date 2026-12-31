"""The worker has to know every job. It does not load the web addresses, which bring most modules in the other tests."""

import re
import subprocess
import sys
from pathlib import Path


def test_the_worker_knows_every_job():
    written = {name for file in Path("kosh").rglob("*.py") for name in re.findall(r'^@job\("([\w.-]+)"\)', file.read_text("utf8"), re.M)}  # fmt: skip
    asked = "import kosh.worker; from kosh.core.jobs import _jobs; print(*sorted(_jobs), sep='\\n', end='')"
    said = subprocess.run([sys.executable, "-c", asked], capture_output=True, text=True, check=True).stdout
    assert written and written == {line for line in said.splitlines() if not line.startswith("{")}
