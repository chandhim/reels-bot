"""Slots, lock file and the posting cadence (FR-SCH-1..3, FR-GATE-5)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from reels_bot.ops.proc import pid_alive

LOCK_MAX_AGE_S = 6 * 3600
CLEAN_DAYS_FOR_TWO_POSTS = 14


class LockBusy(RuntimeError):
    pass


def _is_stale(path: Path, max_age_s: float) -> bool:
    """A lock is stale when it is very old or the run that made it is gone (stopped, crashed, PC restarted)."""
    try:
        if time.time() - path.stat().st_mtime > max_age_s:
            return True
        pid = int(json.loads(path.read_text(encoding="utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return False  # being written or removed right now
    return not pid_alive(pid)


@contextmanager
def file_lock(path: Path, max_age_s: float = LOCK_MAX_AGE_S) -> Iterator[None]:
    """Stop two runs of the same command overlapping (FR-SCH-3). A stale lock is replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if _is_stale(path, max_age_s):
        path.unlink(missing_ok=True)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise LockBusy(f"another run holds {path.name}") from exc
    try:
        os.write(fd, json.dumps({"pid": os.getpid(), "at": time.time()}).encode())
        os.close(fd)
        yield
    finally:
        path.unlink(missing_ok=True)


def to_naive_utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def slot_times_for_day(day: date, slots: list[str], tz: str, posts_per_day: int) -> list[datetime]:
    """Slot datetimes (naive UTC) for one audience-local day, using the first `posts_per_day` slots."""
    zone = ZoneInfo(tz)
    out = []
    for slot in sorted(slots)[:posts_per_day]:
        hour, minute = (int(x) for x in slot.split(":"))
        out.append(to_naive_utc(datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)))
    return out


def next_free_slot(now_utc: datetime, taken: set[datetime], slots: list[str], tz: str, posts_per_day: int) -> datetime:
    """First slot after `now_utc` that no queued video holds."""
    local_today = now_utc.replace(tzinfo=UTC).astimezone(ZoneInfo(tz)).date()
    for offset in range(0, 400):
        for slot in slot_times_for_day(local_today + timedelta(days=offset), slots, tz, posts_per_day):
            if slot > now_utc and slot not in taken:
                return slot
    raise RuntimeError("no free slot found")


def effective_posts_per_day(
    configured: int, last_killswitch_event: datetime | None, first_post_at: datetime | None, now_utc: datetime
) -> int:
    """FR-GATE-5: 2 posts a day only after 14 clean days (no kill-switch event) of posting."""
    if configured < 2:
        return 1
    clean_since = now_utc - timedelta(days=CLEAN_DAYS_FOR_TWO_POSTS)
    if first_post_at is None or first_post_at > clean_since:
        return 1
    if last_killswitch_event is not None and last_killswitch_event.replace(tzinfo=None) > clean_since:
        return 1
    return 2
