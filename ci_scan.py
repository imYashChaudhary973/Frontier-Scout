"""Scheduled scan with a durable delivery checkpoint for disposable Actions runners."""

import os
import subprocess
from pathlib import Path

import tracker
from common import utc_now_iso
from notifiers import deliver_pending
from storage import save_json


def publish(message: str) -> None:
    """Only a fast-forward push can authorize delivery from this checkout."""
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tracker.BASE_DIR, check=True)

    git("add", "--", "state/", "cards/", "dashboard.html")
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=tracker.BASE_DIR).returncode == 0:
        return
    git("commit", "-m", f"chore(tracker): {message} {utc_now_iso()}")
    git("push")


def claim_batch(queue: Path, start: int, batch: list[dict]) -> None:
    """The remote snapshot skips just this request if the runner disappears.

    Restore the local cursor before posting. The normal delivery path will advance
    it on success or leave it untouched for a known failure. The next push records
    that result and retires the temporary copy of the outgoing batch.
    """
    cursor = queue.with_suffix(".offset")
    marker = queue.with_name(f"unconfirmed_{queue.stem.removeprefix('undelivered_')}.json")
    save_json(marker, batch)
    save_json(cursor, start + len(batch))
    try:
        publish("checkpoint webhook batch")
    finally:
        marker.unlink(missing_ok=True)
        save_json(cursor, start)


def run() -> None:
    directory = tracker.EVENTS_LOG.parent
    for marker in directory.glob("unconfirmed_*.json"):
        # No receipt API exists for these webhooks. Keep uncertain sends for
        # inspection instead of guessing that they failed and sending duplicates.
        archive = marker.with_name(f"review_{marker.stem}_{os.environ['GITHUB_RUN_ID']}.json")
        marker.rename(archive)
        print(f"::warning::Previous webhook delivery was interrupted. Check state/{archive.name} before resending.")
    tracker.run_scan(tracker.ALL_PROVIDERS, queue_only=True)
    deliver_pending(tracker.EVENTS_LOG, claim=claim_batch)
    publish("update snapshot")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Use tracker.py scan outside GitHub Actions.")
    run()
