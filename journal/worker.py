"""The background worker loop, run by `manage.py run_worker`."""

from __future__ import annotations

import logging
import os
import socket
import threading
import time

from django.db import close_old_connections
from django.utils import timezone

from agent.llm import LLMClient, LLMUnavailable, get_client
from agent.runner import run_job
from alerts import core as alerts_core
from alerts import service as alerts
from journal import queue

logger = logging.getLogger(__name__)


def worker_name() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def process_one(client: LLMClient, name: str | None = None) -> bool:
    """Claim and run one job. Returns False when the queue had nothing ready."""
    job = queue.claim_next(name or worker_name())
    if job is None:
        return False
    logger.info("Running %s", job)
    try:
        run_job(job, client)
    except LLMUnavailable as exc:
        logger.warning("LLM unavailable for job %s: %s", job.pk, exc)
        alerts_core.llm_failed(timezone.now())
        queue.retry_later(job, str(exc))
    except Exception as exc:  # never let one job take the worker down
        logger.exception("Job %s crashed", job.pk)
        queue.fail(job, f"Unexpected error: {exc.__class__.__name__}: {exc}")
    else:
        alerts_core.llm_ok()
    return True


def run_forever(
    stop: threading.Event,
    *,
    client: LLMClient | None = None,
    poll_seconds: float = 1.0,
    stale_check_seconds: float = 60.0,
) -> None:
    client = client or get_client()
    name = worker_name()
    logger.info("Worker %s started.", name)
    queue.release_stale()
    last_stale_check = time.monotonic()
    while not stop.is_set():
        close_old_connections()
        if time.monotonic() - last_stale_check > stale_check_seconds:
            released = queue.release_stale(timezone.now())
            if released:
                logger.warning("Returned %d stale job(s) to the queue.", released)
            queue.prune_llm_logs()
            try:
                alerts.tick()  # alert checks, then ntfy pushes (quiet hours, daily cap)
            except Exception:
                logger.exception("Alerts tick failed")
            last_stale_check = time.monotonic()
        try:
            worked = process_one(client, name)
        except Exception:
            logger.exception("Worker loop error")
            worked = False
            stop.wait(5)
        if not worked:
            stop.wait(poll_seconds)
    logger.info("Worker %s stopped.", name)
