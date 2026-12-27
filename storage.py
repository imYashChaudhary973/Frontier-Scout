"""Recoverable file updates for the tracker's single scan writer."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Iterable, Iterator


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def stage_log(stage: Path, log: Path, rows: Iterable[dict[str, Any]]) -> None:
    """Record just the new JSON lines and their starting offset for repeatable recovery."""
    offset = log.stat().st_size if log.exists() else 0
    with (stage / (log.name + ".append")).open("wb") as fh:
        fh.write(f"{offset}\n".encode())
        if offset:
            with log.open("rb") as old:
                old.seek(offset - 1)
                if old.read(1) != b"\n":
                    fh.write(b"\n")
        for row in rows:
            fh.write(json.dumps(row).encode() + b"\n")


def _apply_append(path: Path, log: Path) -> None:
    with path.open("rb") as fh:
        offset = int(fh.readline())
        data = fh.read()
    with log.open("r+b" if log.exists() else "w+b") as fh:
        size = fh.seek(0, 2)
        if not offset <= size <= offset + len(data):
            raise RuntimeError(f"Unexpected log size during recovery: {log}")
        fh.seek(offset)
        if not data.startswith(fh.read()):
            raise RuntimeError(f"Unexpected log contents during recovery: {log}")
        fh.seek(offset)
        fh.write(data)
    path.unlink()


def recover_pending(directory: Path) -> None:
    """Finish any interrupted commit before reading the next baseline."""
    pending = directory / ".pending"
    if pending.is_dir():
        for path in list(pending.iterdir()):
            if path.suffix == ".append":
                _apply_append(path, directory / path.stem)
            else:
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
