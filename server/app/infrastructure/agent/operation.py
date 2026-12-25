from __future__ import annotations

import socket
from threading import Event, RLock

from app.infrastructure.db.database import transaction
from app.infrastructure.agent.sharing import check_policy_version
from app.shared.errors import ApiError
from app.shared.observability import log_failure
from app.shared.util import current_user_id, as_json, utc_now


ACTIVE = ('QUEUED', 'PROCESSING')


class AgentOperation:
    """Share one cancellation/commit boundary between a worker and its use case."""

    def __init__(self, task_id: str):
        self.id = task_id
        self.lock = RLock()
        self.stopped = Event()
        self.stop_code = 'CANCELLED'
        self.transport: socket.socket | None = None

    def check(self) -> None:
        if self.stopped.is_set():
            raise ApiError(self.stop_code, '请求已超时' if self.stop_code == 'TIMED_OUT' else '请求已取消',
                           504 if self.stop_code == 'TIMED_OUT' else 409)

    def bind(self, transport: socket.socket) -> None:
        with self.lock:
            self.check()
            self.transport = transport

    def unbind(self) -> None:
        with self.lock:
            self.transport = None

    def attach_scan(self, db, scan_id: str, attempt_id: str) -> None:
        db.execute('UPDATE agent_tasks SET resource_id=?,resource_attempt_id=? WHERE id=?',
                   (scan_id, attempt_id, self.id))

    def check_active(self, db) -> None:
        self.check()
        row = db.execute('SELECT status,policy_version FROM agent_tasks WHERE id=? AND user_id=?',
                         (self.id, current_user_id())).fetchone()
        if row is None or row['status'] not in ACTIVE:
            raise ApiError('CANCELLED', '任务已结束或已清除', 409)
        check_policy_version(db, row['policy_version'])

    def complete(self, db, result: dict, *, persist_result: bool = True) -> None:
        # The caller holds lock through its business transaction's COMMIT.
        self.check()
        db.execute("""UPDATE agent_tasks SET status='SUCCEEDED',result_json=?,finished_at=?
            WHERE id=? AND user_id=? AND status='PROCESSING'""",
                   (as_json(result) if persist_result else None, utc_now(), self.id, current_user_id()))

    def cancel(self, code: str = 'CANCELLED') -> None:
        with self.lock:
            with transaction() as db:
                row = db.execute('SELECT * FROM agent_tasks WHERE id=? AND user_id=?',
                                 (self.id, current_user_id())).fetchone()
                if row is None or row['status'] not in ACTIVE:
                    return
                db.execute('UPDATE agent_tasks SET status=?,error_code=?,error_message=?,finished_at=? WHERE id=?',
                           (code, code, '请求已超时' if code == 'TIMED_OUT' else '请求已取消', utc_now(), self.id))
                if row['kind'] == 'food_vision' and row['resource_id']:
                    db.execute("""UPDATE food_scan_jobs SET status=?,error_code=?
                        WHERE id=? AND attempt_id=? AND status='PROCESSING'""",
                               (code, code, row['resource_id'], row['resource_attempt_id']))
            self.stop_code = code
            self.stopped.set()
            transport, self.transport = self.transport, None
        if transport is not None:
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError as error:
                # Cancellation can race an upstream close; it is already stopped.
                log_failure('Agent transport already disconnected during cancellation', error)
            finally:
                transport.close()
