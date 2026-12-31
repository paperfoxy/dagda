"""The background worker loop, run by `manage.py run_worker`."""

from __future__ import annotations

import logging
import os
import socket
import threading
import time

from django.core.cache import cache
from django.db import close_old_connections, connection
from django.utils import timezone

from agent import conversation
from agent.llm import LLMClient, LLMUnavailable, ReplyWatch, ShuttingDown, get_client
from agent.runner import run_job
from alerts import core as alerts_core
from alerts import service as alerts
from journal import queue
from journal.models import Upkeep

logger = logging.getLogger(__name__)

# When the worker's alert thread last ran. `manage.py alerts_tick --if-worker-down` (the
# systemd timer) only runs the checks itself when this is old, i.e. the worker is down.
ALERTS_SEEN_KEY = "alerts:worker-seen"


def worker_name() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def process_one(client: LLMClient, name: str | None = None) -> bool:
    """Claim and run one job. Returns False when the queue had nothing ready."""
    job = queue.claim_next(name or worker_name())
    if job is None:
        return False
    logger.info("Running %s", job)
    try:
        run_job(job, ReplyWatch(client, alerts_core.llm_ok))
    except ShuttingDown:
        logger.info("Stopping: job %s goes back in the queue.", job.pk)
        queue.put_back(job)
    except LLMUnavailable as exc:
        logger.warning("LLM unavailable for job %s: %s", job.pk, exc)
        alerts_core.llm_failed(timezone.now())
        queue.retry_later(job, str(exc))
    except Exception as exc:  # never let one job take the worker down
        logger.exception("Job %s crashed", job.pk)
        queue.fail(job, f"Unexpected error: {exc.__class__.__name__}: {exc}")
    return True


def alerts_tick() -> None:
    """One round of alert checks and ntfy pushes, and a note that the worker ran it."""
    try:
        alerts.tick()  # alert checks, then ntfy pushes (quiet hours, daily cap)
    except Exception:
        logger.exception("Alerts tick failed")
    from agent.registry import registry

    for tracker in registry.enabled():
        try:
            tracker.tick(timezone.now())
        except Exception:
            logger.exception("%s tick failed", tracker.slug)
    cache.set(ALERTS_SEEN_KEY, time.time(), timeout=None)


def _alerts_loop(stop: threading.Event, every: float) -> None:
    """Alerts on their own thread, so a 5-minute brigit call doesn't hold up a push."""
    try:
        while True:
            close_old_connections()
            alerts_tick()
            if stop.wait(every):
                return
    finally:
        connection.close()


def run_forever(
    stop: threading.Event,
    *,
    client: LLMClient | None = None,
    poll_seconds: float = 1.0,
    stale_check_seconds: float = 60.0,
    idle_seconds: float = 10.0,
) -> None:
    client = client or get_client()
    name = worker_name()
    logger.info("Worker %s started.", name)
    orphans = queue.release_orphans(name)
    if orphans:
        logger.warning("Put back %d job(s) left running by an earlier worker.", orphans)
    # nothing brigit was doing on its own outlives the worker
    Upkeep.objects.filter(state=Upkeep.State.RUNNING).update(
        state=Upkeep.State.STOPPED,
        finished_at=timezone.now(),
        note="Stopped because Dagda restarted.",
    )
    queue.release_stale()
    alert_thread = threading.Thread(
        target=_alerts_loop, args=(stop, stale_check_seconds), name="alerts", daemon=True
    )
    alert_thread.start()
    last_stale_check = time.monotonic()
    last_idle = float("-inf")  # brigit starts reading as soon as the worker is up
    while not stop.is_set():
        close_old_connections()
        if time.monotonic() - last_stale_check > stale_check_seconds:
            released = queue.release_stale(timezone.now())
            if released:
                logger.warning("Returned %d stale job(s) to the queue.", released)
            queue.prune_llm_logs()
            last_stale_check = time.monotonic()
        try:
            worked = process_one(client, name)
        except Exception:
            logger.exception("Worker loop error")
            worked = False
            stop.wait(5)
        if not worked and time.monotonic() - last_idle > idle_seconds:
            last_idle = time.monotonic()
            try:
                conversation.idle(client)
            except Exception:
                logger.exception("Condensing the conversation failed")
        if not worked:
            stop.wait(poll_seconds)
    alert_thread.join(10)
    logger.info("Worker %s stopped.", name)
