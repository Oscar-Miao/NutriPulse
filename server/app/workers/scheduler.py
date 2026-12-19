from __future__ import annotations

import threading
import time

from app.infrastructure.content.feed import refresh_feed
from app.infrastructure.db.backup import automatic_backup
from app.shared.observability import log_failure
from app.application.profile.data_policy import cleanup_expired


def start_feed_worker() -> None:
    def loop():
        while True:
            try:
                refresh_feed()
            except Exception as error:
                log_failure("Feed refresh failed", error)
            time.sleep(6 * 60 * 60)
    threading.Thread(target=loop, name="feed-refresh", daemon=True).start()


def start_backup_worker() -> None:
    def loop():
        while True:
            try:
                automatic_backup()
            except Exception as error:
                log_failure("Backup failed", error)
            time.sleep(60 * 60)
    threading.Thread(target=loop, name="database-backup", daemon=True).start()


def start_retention_worker() -> threading.Event:
    stop = threading.Event()
    def loop():
        while not stop.is_set():
            try:
                cleanup_expired()
            except Exception as error:
                log_failure('Data retention cleanup failed', error)
            stop.wait(60 * 60)
    threading.Thread(target=loop, name='privacy-retention', daemon=True).start()
    return stop
