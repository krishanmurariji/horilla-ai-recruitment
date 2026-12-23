"""
entra_id/scheduler.py

One light job every 5 minutes asks "is the automatic sync due?" (auto-sync on, and the configured number of
hours since the last attempt). The timing lives in the database, so a changed interval applies within
5 minutes without a restart, and survives restarts. Only one web worker runs scheduled jobs
(horilla/scheduler_guard.py), and a sync claims a database marker first, so it never runs twice at once.
"""

import sys

from apscheduler.schedulers.background import BackgroundScheduler

from entra_id.sync import tick

SKIP = ["makemigrations", "migrate", "compilemessages", "flush", "shell", "test", "collectstatic"]

if not any(cmd in sys.argv for cmd in SKIP):
    scheduler = BackgroundScheduler()
    scheduler.add_job(tick, "interval", minutes=5, id="entra_id_sync_tick", max_instances=1, coalesce=True)
    scheduler.start()
