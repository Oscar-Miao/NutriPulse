from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.infrastructure.agent import chat_memory
from app.infrastructure.agent.sharing import POLICY_LOCK, close_revoked, policy_row, revoke_sharing_locked
from app.infrastructure.db.database import connect, transaction
from app.shared.errors import ApiError, require
from app.shared.util import current_user_id, utc_now


def get_settings() -> dict:
    with POLICY_LOCK, connect() as db:
        settings = policy_row(db)
    settings['audit_retention_days'] = 180
    settings['server_stores_photos'] = False
    return settings


def update_settings(data: dict, *, on_change=None) -> dict:
    required = {'agent_sharing_enabled', 'chat_retention_days', 'photo_retention_days', 'version'}
    require(set(data) == required, '请完整提交共享、保留天数和设置版本')
    require(type(data['agent_sharing_enabled']) is bool, '共享开关必须为布尔值')
    require(type(data['chat_retention_days']) is int and data['chat_retention_days'] in (0, 30, 90),
            '对话保留天数需为 0、30 或 90')
    require(type(data['photo_retention_days']) is int and data['photo_retention_days'] in (-1, 0, 7),
            '照片保留天数需为 -1、0 或 7')
    require(type(data['version']) is int and data['version'] >= 1, '设置版本无效')
    transports = []
    with POLICY_LOCK:
        with transaction() as db:
            previous = policy_row(db)
            if previous['version'] != data['version']:
                raise ApiError('VERSION_CONFLICT', '隐私设置已更新，请重新读取后再决定', 409)
            if all(previous[key] == data[key] for key in required):
                return get_settings()
            from app.application.profile.service import _profile_state
            from app.application.profile import provenance
            before_state = _profile_state(db)
            db.execute('''UPDATE privacy_settings SET agent_sharing_enabled=?,chat_retention_days=?,
                photo_retention_days=?,version=version+1,updated_at=? WHERE user_id=?''',
                       (data['agent_sharing_enabled'], data['chat_retention_days'],
                        data['photo_retention_days'], utc_now(), current_user_id()))
            if data['chat_retention_days'] == 0:
                db.execute('DELETE FROM chat_messages WHERE session_id IN (SELECT id FROM chat_sessions WHERE user_id=?)',
                           (current_user_id(),))
                db.execute("UPDATE agent_tasks SET result_json=NULL WHERE user_id=? AND kind='food_chat'", (current_user_id(),))
                db.execute("UPDATE agent_runs SET output_json=NULL WHERE user_id=? AND agent_type='food_chat'", (current_user_id(),))
            provenance.record_changes(db, before_state, _profile_state(db),
                                      ('privacy.' + key for key in provenance.PRIVACY_FIELDS), 'manual')
        if not data['agent_sharing_enabled']:
            transports = revoke_sharing_locked()
        if previous['chat_retention_days'] != data['chat_retention_days']:
            chat_memory.clear_all()
        # Serialize cancellation with submissions so a task using the new policy
        # cannot be swept up after this settings change has already committed.
        if on_change:
            on_change()
    close_revoked(transports)
    cleanup_expired()
    return get_settings()


def cleanup_expired(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    audit_cutoff = (now - timedelta(days=180)).isoformat()
    with POLICY_LOCK, transaction() as db:
        settings = policy_row(db)
        days = settings['chat_retention_days']
        chat_cutoff = (now - (timedelta(days=days) if days else timedelta(minutes=30))).isoformat()
        counts = {}
        counts['chat_messages'] = db.execute('''DELETE FROM chat_messages WHERE session_id IN
            (SELECT id FROM chat_sessions WHERE user_id=?) AND
            (?=0 OR datetime(created_at)<=datetime(?))''', (current_user_id(), days, chat_cutoff)).rowcount
        counts['chat_task_contents'] = db.execute('''UPDATE agent_tasks SET result_json=NULL
            WHERE user_id=? AND kind='food_chat' AND result_json IS NOT NULL AND
            (?=0 OR datetime(created_at)<=datetime(?))''', (current_user_id(), days, chat_cutoff)).rowcount
        counts['chat_audit_contents'] = db.execute('''UPDATE agent_runs SET output_json=NULL
            WHERE user_id=? AND agent_type='food_chat' AND output_json IS NOT NULL
            AND (?=0 OR datetime(created_at)<=datetime(?))''', (current_user_id(), days, chat_cutoff)).rowcount
        counts['chat_sessions'] = db.execute('''DELETE FROM chat_sessions WHERE user_id=?
            AND datetime(last_activity_at)<=datetime(?)
            AND NOT EXISTS (SELECT 1 FROM chat_messages m WHERE m.session_id=chat_sessions.id)
            AND NOT EXISTS (SELECT 1 FROM agent_tasks t WHERE t.scope_key=chat_sessions.id
                AND t.status IN ('QUEUED','PROCESSING'))''', (current_user_id(), chat_cutoff)).rowcount
        # Long-lived diagnostic reports keep their own model/hash/evidence snapshot.
        db.execute('''UPDATE diagnostic_reports SET agent_run_id=NULL WHERE agent_run_id IN
            (SELECT id FROM agent_runs WHERE user_id=? AND datetime(created_at)<=datetime(?))''',
                   (current_user_id(), audit_cutoff))
        counts['agent_runs'] = db.execute('DELETE FROM agent_runs WHERE user_id=? AND datetime(created_at)<=datetime(?)',
                                         (current_user_id(), audit_cutoff)).rowcount
        counts['agent_tasks'] = db.execute('''DELETE FROM agent_tasks WHERE user_id=? AND
            status NOT IN ('QUEUED','PROCESSING') AND datetime(created_at)<=datetime(?)''',
                                          (current_user_id(), audit_cutoff)).rowcount
        counts['food_scan_jobs'] = db.execute('''DELETE FROM food_scan_jobs WHERE user_id=?
            AND status!='PROCESSING' AND datetime(created_at)<=datetime(?)''', (current_user_id(), audit_cutoff)).rowcount
        chat_memory.expire()
    return counts
