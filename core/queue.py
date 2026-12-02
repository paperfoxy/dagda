import threading
import time
import logging
from django.db import transaction
from django.db.models import F
from .models import Task

logger = logging.getLogger(__name__)

_worker_thread = None
_stop_event = threading.Event()


def _worker_loop():
    """
    Background loop that polls the database for pending tasks.
    """
    from core.llm_client import process_task

    logger.info("Background Task Worker started.")

    while not _stop_event.is_set():
        try:
            # Use transaction to ensure atomicity when picking up a task
            # We use a simple select_for_update to prevent multiple workers (if we ever run multiple) from grabbing the same task
            task = None
            with transaction.atomic():
                task = Task.objects.filter(status=Task.STATUS_PENDING).select_for_update().first()
                if task:
                    task.status = Task.STATUS_PROCESSING
                    task.save(update_fields=['status', 'updated_at'])
                    task.refresh_from_db()  # Get the updated row

            if task:
                logger.info(f"Worker picked up Task {task.id}: {task.user_input[:50]}...")
                # Process the task. This is the slow part (LLM calls).
                process_task(task)
            else:
                # No tasks, sleep briefly to avoid hammering the DB
                time.sleep(1)

        except Exception as e:
            logger.exception(f"Error in worker loop: {e}")
            time.sleep(2)  # Back off if there's an error

    logger.info("Background Task Worker stopped.")


def start_worker():
    """Start the background worker thread if it's not already running."""
    global _worker_thread
    if _worker_thread is None or not _worker_thread.is_alive():
        _stop_event.clear()
        _worker_thread = threading.Thread(target=_worker_loop, daemon=True, name="TaskQueueWorker")
        _worker_thread.start()


def stop_worker():
    """Signal the worker to stop."""
    global _stop_event
    _stop_event.set()


def submit_task(user_input, max_steps=5):
    """
    Create a new Task in the database with PENDING status.
    """
    task = Task.objects.create(
        user_input=user_input,
        max_steps=max_steps,
        status=Task.STATUS_PENDING
    )
    return task