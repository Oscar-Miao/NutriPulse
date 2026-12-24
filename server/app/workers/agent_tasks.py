from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Condition, Timer

from app.application.nutrition.scan import create_scan
from app.application.recommendation.chat import get_chat, send_message
from app.infrastructure.agent.operation import ACTIVE, AgentOperation
from app.infrastructure.agent import chat_memory
from app.infrastructure.agent.sharing import POLICY_LOCK, policy_row
from app.infrastructure.db.database import connect, transaction
from app.shared.errors import ApiError, require
from app.shared.observability import log_failure
from app.shared.util import current_user_id, user_scope, as_json, new_id, utc_now


def get_task(task_id: str) -> dict:
    with POLICY_LOCK, connect() as db:
        row = db.execute('SELECT * FROM agent_tasks WHERE id=? AND user_id=?', (task_id, current_user_id())).fetchone()
        if row is None:
            raise ApiError('NOT_FOUND', 'Agent 任务不存在', 404)
        if row['kind'] == 'food_chat':
            days = policy_row(db)['chat_retention_days']
            fresh = days > 0 and db.execute("SELECT datetime(?)>datetime('now',?)",
                                           (row['created_at'], f'-{days} days')).fetchone()[0]
            result = json.loads(row['result_json']) if fresh and row['result_json'] else (
                chat_memory.result(task_id) if days == 0 else None)
        else:
            result = json.loads(row['result_json']) if row['result_json'] else None
        response = {key: row[key] for key in ('id', 'kind', 'status', 'error_code', 'error_message',
                                            'created_at', 'finished_at')} | {'result': result}
        if row['status'] == 'SUCCEEDED' and result is None:
            response.update(error_code='CONTENT_NOT_RETAINED', error_message='此对话内容未保留或已清除，请新建对话')
        return response


class AgentTasks:
    def __init__(self):
        self.changed = Condition()
        self.revision = 0
        self.operations: dict[str, tuple[AgentOperation, Timer]] = {}
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='nutripulse-agent')

    def recover(self) -> None:
        # Images stay in memory, so a restart requires an explicit client retry.
        with transaction() as db:
            db.execute("""UPDATE food_scan_jobs SET status='FAILED',error_code='SERVER_RESTARTED'
                WHERE status='PROCESSING' AND id IN (SELECT resource_id FROM agent_tasks
                WHERE status IN ('QUEUED','PROCESSING') AND kind='food_vision')""")
            db.execute("""UPDATE agent_tasks SET status='FAILED',error_code='SERVER_RESTARTED',
                error_message='电脑服务已重启，请重试',finished_at=? WHERE status IN ('QUEUED','PROCESSING')""",
                       (utc_now(),))

    def start(self, data: dict, key: str | None) -> dict:
        require(isinstance(key, str) and re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', key) is not None,
                'Agent 请求需提供有效 Idempotency-Key')
        kind, payload = data.get('kind'), data.get('payload')
        require(kind in ('food_vision', 'food_chat') and isinstance(payload, dict), 'Agent 任务格式无效')
        if kind == 'food_chat':
            scope = data.get('chat_id')
            require(isinstance(scope, str) and re.fullmatch(r'[0-9a-f]{32}', scope) is not None, '对话标识无效')
            content = payload.get('content')
            require(isinstance(content, str) and 1 <= len(content.strip()) <= 1000, '消息需在 1-1000 字之间')
        else:
            scope = data.get('scan_operation_key')
            require(isinstance(scope, str) and re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', scope) is not None,
                    '识餐重试键无效')
        digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                          separators=(',', ':')).encode('utf-8')).hexdigest()
        with POLICY_LOCK, self.changed:
            with transaction() as db:
                policy = policy_row(db)
                old = db.execute('SELECT * FROM agent_tasks WHERE user_id=? AND idempotency_key=?',
                                 (current_user_id(), key)).fetchone()
                if old:
                    require(old['input_hash'] == digest, '同一请求键不能用于不同内容', 'VERSION_CONFLICT')
                    return get_task(old['id'])
                if not policy['agent_sharing_enabled']:
                    raise ApiError('AGENT_SHARING_DISABLED', '联网 AI 共享已关闭，请先在隐私设置中开启', 403)
                if kind == 'food_chat':
                    require(get_chat(scope)['session']['status'] == 'ACTIVE', '对话已结束')
                running = db.execute("""SELECT id,input_hash FROM agent_tasks WHERE user_id=? AND kind=?
                    AND scope_key=? AND status IN ('QUEUED','PROCESSING')""", (current_user_id(), kind, scope)).fetchone()
                if running:
                    require(running['input_hash'] == digest, '上一条请求仍在处理中，请先取消或等待', 'VERSION_CONFLICT')
                    return get_task(running['id'])
                ident = new_id()
                db.execute("""INSERT INTO agent_tasks(id,user_id,kind,scope_key,idempotency_key,input_hash,status,created_at,policy_version)
                    VALUES (?,?,?,?,?,?,'QUEUED',?,?)""", (ident, current_user_id(), kind, scope, key, digest, utc_now(), policy['version']))
            operation = AgentOperation(ident)
            timer = Timer(60, self.stop, args=(ident, 'TIMED_OUT'))
            timer.daemon = True
            self.operations[ident] = (operation, timer)
            timer.start()
            task_user_id = current_user_id()
            self.pool.submit(self._run, task_user_id, operation, kind, scope, payload)
        return get_task(ident)

    def _run(self, task_user_id: str, operation: AgentOperation, kind: str, scope: str, payload: dict) -> None:
        with user_scope(task_user_id):
            self._run_scoped(operation, kind, scope, payload)

    def _run_scoped(self, operation: AgentOperation, kind: str, scope: str, payload: dict) -> None:
        try:
            with operation.lock, transaction() as db:
                operation.check()
                db.execute("UPDATE agent_tasks SET status='PROCESSING' WHERE id=?", (operation.id,))
            with self.changed:
                self.revision += 1
                self.changed.notify_all()
            if kind == 'food_vision':
                create_scan(payload, scope, operation=operation)
            else:
                send_message(scope, payload['content'], operation=operation)
        except Exception as error:
            # This is the outer boundary for a detached background use case.
            if isinstance(error, ApiError):
                code, message = error.code, error.message
                if error.status >= 500:
                    log_failure('Agent background service failed', error)
            else:
                code, message = 'INTERNAL_ERROR', '任务失败，请重试'
                log_failure('Agent background task failed', error)
            with operation.lock, transaction() as db:
                db.execute("""UPDATE agent_tasks SET status=?,error_code=?,error_message=?,finished_at=?
                    WHERE id=? AND status IN ('QUEUED','PROCESSING')""",
                           ('TIMED_OUT' if code == 'AGENT_TIMEOUT' else 'FAILED', code, message, utc_now(), operation.id))
        finally:
            with self.changed:
                entry = self.operations.pop(operation.id, None)
                if entry:
                    entry[1].cancel()
                self.revision += 1
                self.changed.notify_all()

    def cancel(self, task_id: str, code: str = 'CANCELLED') -> dict:
        get_task(task_id)
        self.stop(task_id, code)
        return get_task(task_id)

    def stop(self, task_id: str, code: str = 'CANCELLED') -> None:
        with self.changed:
            entry = self.operations.get(task_id)
        if entry:
            entry[0].cancel(code)
        with self.changed:
            self.revision += 1
            self.changed.notify_all()

    def close(self) -> None:
        self.cancel_all()
        self.pool.shutdown(wait=True, cancel_futures=True)

    def cancel_all(self) -> None:
        with self.changed:
            entries = list(self.operations.values())
        for operation, timer in entries:
            timer.cancel()
            operation.cancel()
