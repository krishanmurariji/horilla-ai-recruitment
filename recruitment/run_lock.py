"""
recruitment/run_lock.py

The "is running" lock of a candidate's background AI jobs (AI Score, Job
Match, the History tab's AI overview), kept in recruitment.models.AIRunLock
so every app-server process and worker sees the same lock.

- claim() is one conditional UPDATE: of any number of simultaneous claims,
  exactly one wins, also over a lock left behind by a run that was killed
  (a cache.add() over an expired database-cache entry is not atomic, so it
  let several in at once).
- A lock expires after the time it was claimed for, so a run killed by a
  restart or redeploy can't leave the candidate marked as busy for good.
- release() frees the lock only for the run holding it (its token): a run
  that outlived its lock leaves the lock of the run that started after it
  alone.
"""

import uuid
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from recruitment.models import AIRunLock


def _now():
    return timezone.now()


def claim(name: str, seconds: int) -> str | None:
    """
    Takes the lock `name` for `seconds`, unless a run holds it. Returns the
    token to release it with, or None if another run holds it.
    """
    AIRunLock.objects.get_or_create(name=name)
    token = uuid.uuid4().hex
    now = _now()
    # The database re-checks the condition on the row it updates, after any
    # concurrent claim has committed, so only one claim can match.
    claimed = (
        AIRunLock.objects.filter(name=name)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__lte=now))
        .update(token=token, expires_at=now + timedelta(seconds=seconds))
    )
    return token if claimed else None


def release(name: str, token: str) -> None:
    """Frees the lock `name` if it's still held with `token`."""
    AIRunLock.objects.filter(name=name, token=token).update(token="", expires_at=None)


def is_running(name: str) -> bool:
    return AIRunLock.objects.filter(name=name, expires_at__gt=_now()).exists()
