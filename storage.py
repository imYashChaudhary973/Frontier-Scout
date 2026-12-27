"""Recoverable file updates for the tracker's single scan writer."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterator


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def recover_pending(directory: Path) -> None:
    """Finish any interrupted commit before reading the next baseline."""
    pending = directory / ".pending"
    if pending.is_dir():
        for path in list(pending.iterdir()):
            path.replace(directory / path.name)
        pending.rmdir()


@contextmanager
def stage_updates(directory: Path) -> Iterator[Path]:
    """Publish a complete set of file replacements before applying any of them."""
    directory.mkdir(parents=True, exist_ok=True)
    recover_pending(directory)
    with TemporaryDirectory(dir=directory, prefix=".staging-") as tmp:
        stage = Path(tmp)
        yield stage
        stage.rename(directory / ".pending")
    recover_pending(directory)
