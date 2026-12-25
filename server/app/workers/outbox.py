"""Transactional delivery of committed ledger events to the energy cache.

No external calls occur while holding the SQLite write transaction. A receipt,
cache invalidation and DONE status commit together, so a crash cannot leave a
durably claimed event stranded between effects and acknowledgement.
"""
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
import threading

from app.infrastructure.db.database import connect, transaction
from app.shared.errors import ApiError, require
from app.shared.observability import log_failure
from app.shared.util import current_user_id, valid_date


CONSUMER = 'energy-cache-v1'
MAX_FAILURES = 5
DAY_EVENTS = {'MealLogged', 'MealStatusChanged', 'MealRestored', 'WorkoutCompleted', 'WaterLogged'}
TRANSIENT_SQLITE = {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_IOERR,
                    sqlite3.SQLITE_FULL, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_INTERRUPT}


def _invalidate(db, event) -> None:
    try:
        payload = json.loads(event['payload_json'])
    except ValueError as error:
        raise ApiError('INVALID_EVENT', 'Outbox payload is not JSON') from error
    require(isinstance(payload, dict), 'Outbox payload must be an object', 'INVALID_EVENT')
    kind = event['event_type']
    if kind in DAY_EVENTS:
        day = valid_date(payload.get('local_date'))
    elif kind == 'WaterAdjusted':
        day = valid_date(event['aggregate_id'])
    elif kind == 'DeviceSamplesImported':
        # Existing device events describe a connection, not all changed dates.
        # Weight imports can also change future targets. In this single-user
        # contract invalidate that user's cache, rather than inventing dates.
        db.execute('DELETE FROM daily_energy_snapshots WHERE user_id=?', (current_user_id(),))
        return
    else:
        raise ApiError('UNSUPPORTED_EVENT', 'No consumer for this Outbox event')
    db.execute('DELETE FROM daily_energy_snapshots WHERE user_id=? AND local_date=?', (current_user_id(), day))


def process_one() -> dict | None:
    """Worker entry and exception boundary; return one durable delivery result."""
    now = datetime.now(timezone.utc)
    stamp = now.isoformat(timespec='seconds')
    # Fast read-only probe avoids acquiring a SQLite BEGIN IMMEDIATE write lock while idle.
    with connect() as probe:
        has_due = probe.execute('''SELECT 1 FROM outbox_events WHERE status IN ('PENDING','RETRY')
            AND (next_retry_at IS NULL OR datetime(next_retry_at)<=datetime(?)) LIMIT 1''', (stamp,)).fetchone()
    if has_due is None:
        return None
    with transaction() as db:
        event = db.execute('''SELECT * FROM outbox_events WHERE status IN ('PENDING','RETRY')
            AND (next_retry_at IS NULL OR datetime(next_retry_at)<=datetime(?)) ORDER BY rowid LIMIT 1''',
            (stamp,)).fetchone()
        if event is None:
            return None
        received = db.execute('SELECT 1 FROM outbox_consumptions WHERE event_id=? AND consumer=?',
                              (event['id'], CONSUMER)).fetchone()
        db.execute('SAVEPOINT outbox_delivery')
        try:
            if received is None:
                _invalidate(db, event)
                db.execute('INSERT INTO outbox_consumptions(event_id,consumer,processed_at) VALUES (?,?,?)',
                           (event['id'], CONSUMER, stamp))
            db.execute("""UPDATE outbox_events SET status='DONE',processed_at=?,next_retry_at=NULL,
                last_error_code=NULL,last_error_type=NULL WHERE id=?""", (stamp, event['id']))
        except Exception as error:
            # This is the outer delivery boundary: recover the event transaction
            # and retain the original exception chain in redacted diagnostics.
            db.execute('ROLLBACK TO outbox_delivery')
            db.execute('RELEASE outbox_delivery')
            code = getattr(error, 'sqlite_errorcode', None)
            transient = isinstance(error, sqlite3.OperationalError) and code is not None and (code & 255) in TRANSIENT_SQLITE
            failures = event['retry_count'] + 1
            status = 'RETRY' if transient and failures < MAX_FAILURES else 'DEAD'
            retry_at = (now + timedelta(seconds=2 ** (failures - 1))).isoformat(timespec='seconds') if status == 'RETRY' else None
            error_code = error.code if isinstance(error, ApiError) else getattr(error, 'sqlite_errorname', None)
            db.execute('''UPDATE outbox_events SET status=?,retry_count=?,next_retry_at=?,
                last_error_code=?,last_error_type=? WHERE id=?''',
                (status, failures, retry_at, error_code, type(error).__name__, event['id']))
            log_failure('Outbox delivery failed', error)
            return {'id': event['id'], 'status': status, 'retry_count': failures, 'next_retry_at': retry_at}
        else:
            db.execute('RELEASE outbox_delivery')
            return {'id': event['id'], 'status': 'DONE', 'duplicate': received is not None}


def requeue_dead(event_id: str) -> dict:
    require(isinstance(event_id, str) and re.fullmatch('[0-9a-f]{32}', event_id) is not None, 'Outbox event ID is invalid')
    with transaction() as db:
        changed = db.execute("""UPDATE outbox_events SET status='PENDING',retry_count=0,next_retry_at=NULL,
            processed_at=NULL,last_error_code=NULL,last_error_type=NULL WHERE id=? AND status='DEAD'""", (event_id,)).rowcount
        require(changed == 1, 'Only an existing dead-letter event can be requeued', 'EVENT_NOT_DEAD')
    return {'id': event_id, 'status': 'PENDING'}


def start_outbox_worker() -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()

    def loop():
        idle_wait = 1.0
        while not stop.is_set():
            try:
                result = process_one()
            except Exception as error:
                # If SQLite cannot even record a failed attempt, its enclosing
                # transaction rolls back. The pending row survives for recovery.
                log_failure('Outbox worker database boundary failed', error)
                stop.wait(2)
            else:
                if result is None:
                    stop.wait(idle_wait)
                    idle_wait = min(idle_wait * 1.5, 5.0)
                else:
                    idle_wait = 1.0

    thread = threading.Thread(target=loop, name='outbox-delivery', daemon=True)
    thread.start()
    return stop, thread
