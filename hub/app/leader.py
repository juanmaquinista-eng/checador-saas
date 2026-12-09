"""Only one server runs the scheduled jobs (report e-mails, alerts, backups, retention, BioStar X syncs).

With several servers behind a load balancer each one starts the same loops; without this every company would get
each scheduled report once per server. The servers share a lease in the database: whoever holds it runs the jobs and
renews it; if that server stops, another one takes over when the lease expires.
"""
from __future__ import annotations

import os
import socket
import time
import uuid

from sqlalchemy.exc import IntegrityError

from app.db import SessionLocal
from app.models import AppSetting

KEY = "lease:scheduled-jobs"
TTL = 180  # seconds another server waits before taking over from one that stopped without letting go
RENEW = 30
ME = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
_state = {"leader": False, "checked": 0.0}


def _claim(now: float) -> bool:
    lease = f"{ME}|{now + TTL:.0f}"
    with SessionLocal() as db:
        row = db.get(AppSetting, KEY)
        if row is None:
            db.add(AppSetting(key=KEY, value=lease))
            try:
                db.commit()
                return True
            except IntegrityError:  # another server created it first
                return False
        holder, _, until = row.value.partition("|")
        if holder != ME and float(until or 0) > now:
            return False
        # compare-and-swap: only one of the servers racing for an expired lease wins it
        won = db.query(AppSetting).filter(AppSetting.key == KEY, AppSetting.value == row.value) \
            .update({AppSetting.value: lease}, synchronize_session=False)
        db.commit()
        return won == 1


def is_leader() -> bool:
    """True on the one server that runs the scheduled jobs. Hits the database at most every RENEW seconds."""
    now = time.time()
    if now - _state["checked"] >= RENEW:
        _state["leader"], _state["checked"] = _claim(now), now
    return _state["leader"]


def release() -> None:
    """On a clean stop the lease is let go at once, so a restarted or another server resumes the jobs right away."""
    with SessionLocal() as db:
        db.query(AppSetting).filter(AppSetting.key == KEY, AppSetting.value.like(ME + "|%")) \
            .update({AppSetting.value: f"{ME}|0"}, synchronize_session=False)
        db.commit()
    _state["leader"], _state["checked"] = False, 0.0
