"""Dedicated calendar capture process. The managed launcher binds its worker after setup."""

from .production import *  # noqa: F403

# Deliberately disabled until the managed launcher passes a worker-only handoff in process.
CALENDAR_CAPTURE_CONTROLLER: object | None = None
