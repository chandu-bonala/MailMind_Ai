"""Single-process worker for scheduled Telegram inbox digests.

Run separately from Flask's web server, or use the embedded worker in run_dev.py:
    python -m app.telegram_scheduler
"""

import logging
import os
import threading
import time
from pathlib import Path

from . import create_app
from .services.telegram_bot import process_telegram_updates
from .services.telegram_digest import process_due_reminders, process_due_schedules


def _acquire_scheduler_lock(instance_path: str):
    """Hold an OS-level lock so only one local digest worker can run."""
    lock_path = Path(instance_path) / "telegram_scheduler.lock"
    lock_file = lock_path.open("a+b")
    lock_file.seek(0, os.SEEK_END)
    if lock_file.tell() == 0:
        lock_file.write(b"0")
        lock_file.flush()
    lock_file.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_file.close()
        return None
    return lock_file


def run_scheduler_loop(app) -> None:
    lock_file = _acquire_scheduler_lock(app.instance_path)
    if lock_file is None:
        app.logger.error("A MailMind Telegram scheduler worker is already running; exiting.")
        return
    app.logger.info("MailMind Telegram digest scheduler started.")
    next_schedule_check = 0.0
    while True:
        try:
            with app.app_context():
                # Long polling keeps the private chat bot responsive while the
                # same worker continues to run scheduled digests.
                process_telegram_updates(long_poll_timeout=5)
                now = time.monotonic()
                if now >= next_schedule_check:
                    if app.config.get("TELEGRAM_BOT_TOKEN") and app.config.get("TELEGRAM_CHAT_ID"):
                        process_due_schedules()
                        process_due_reminders()
                    next_schedule_check = now + 30
        except Exception as exc:
            app.logger.error("Telegram scheduler iteration failed: error_type=%s", type(exc).__name__)
        time.sleep(1)


def start_background_scheduler(app) -> threading.Thread:
    """Start the locked scheduler alongside the local development server."""
    worker = threading.Thread(
        target=run_scheduler_loop,
        args=(app,),
        name="mailmind-telegram-scheduler",
        daemon=True,
    )
    worker.start()
    return worker


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = create_app()
    run_scheduler_loop(app)


if __name__ == "__main__":
    main()
