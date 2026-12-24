"""Single-user data portability and explicitly confirmed category erasure.

Only fixed SQL templates are used. Public food, recipe, exercise and article
catalogues are deliberately excluded from personal exports and erasure.
"""

from __future__ import annotations

import json

from app.infrastructure.db.database import connect, transaction
from app.infrastructure.agent import chat_memory
from app.infrastructure.agent.sharing import POLICY_LOCK, policy_row, revoke_sharing_locked, close_revoked
from app.shared.errors import require
from app.shared.observability import log_failure
from app.shared.util import current_user_id, utc_now


EXPORT_QUERIES = {
    'privacy_settings': 'SELECT * FROM privacy_settings WHERE user_id=?',
    'measurement_history_versions': 'SELECT * FROM measurement_history_versions WHERE user_id=?',
    "users": "SELECT * FROM users WHERE id=?",
    "profiles": "SELECT * FROM profiles WHERE user_id=?",
    'profile_avatars': 'SELECT * FROM profile_avatars WHERE user_id=?',
    'avatar_update_requests': 'SELECT * FROM avatar_update_requests WHERE user_id=?',
    "body_measurements": "SELECT * FROM body_measurements WHERE user_id=? ORDER BY measured_at",
    "goals": "SELECT * FROM goals WHERE user_id=? ORDER BY start_date",
    "nutrition_targets": "SELECT * FROM nutrition_targets WHERE user_id=? ORDER BY effective_from",
    'metabolic_calibrations': 'SELECT * FROM metabolic_calibrations WHERE user_id=? ORDER BY created_at',
    'metabolic_calibration_meals': '''SELECT m.* FROM metabolic_calibration_meals m
        JOIN metabolic_calibrations c ON c.id=m.calibration_id WHERE c.user_id=?''',
    'metabolic_calibration_measurements': '''SELECT m.* FROM metabolic_calibration_measurements m
        JOIN metabolic_calibrations c ON c.id=m.calibration_id WHERE c.user_id=?''',
    'metabolic_calibration_source_samples': '''SELECT s.* FROM metabolic_calibration_source_samples s
        JOIN metabolic_calibrations c ON c.id=s.calibration_id WHERE c.user_id=?''',
    'profile_field_events': 'SELECT * FROM profile_field_events WHERE user_id=? ORDER BY rowid',
    "user_allergies": "SELECT * FROM user_allergies WHERE user_id=?",
    "user_dietary_restrictions": "SELECT * FROM user_dietary_restrictions WHERE user_id=?",
    "user_preferences": "SELECT * FROM user_preferences WHERE user_id=?",
    "dining_preferences": "SELECT * FROM dining_preferences WHERE user_id=?",
    "training_profiles": "SELECT * FROM training_profiles WHERE user_id=?",
    "meals": "SELECT * FROM meals WHERE user_id=? ORDER BY local_date",
    "meal_items": "SELECT i.* FROM meal_items i JOIN meals m ON m.id=i.meal_id WHERE m.user_id=?",
    "water_logs": "SELECT * FROM water_logs WHERE user_id=? ORDER BY local_date",
    'water_day_versions': 'SELECT * FROM water_day_versions WHERE user_id=? ORDER BY local_date',
    "workout_sessions": "SELECT * FROM workout_sessions WHERE user_id=? ORDER BY local_date",
    'workout_calculation_inputs': '''SELECT id,calculation_inputs_json FROM workout_sessions
        WHERE user_id=? AND calculation_inputs_json IS NOT NULL''',
    "exercise_sets": "SELECT s.* FROM exercise_sets s JOIN workout_sessions w ON w.id=s.session_id WHERE w.user_id=?",
    "user_plan_enrollments": "SELECT * FROM user_plan_enrollments WHERE user_id=?",
    'plan_enrollment_requests': 'SELECT * FROM plan_enrollment_requests WHERE user_id=?',
    "plan_session_instances": """SELECT s.* FROM plan_session_instances s
        JOIN user_plan_enrollments e ON e.id=s.enrollment_id WHERE e.user_id=? ORDER BY s.scheduled_date""",
    # Never export a credential reference even when it is currently unused.
    "device_connections": """SELECT id,user_id,provider,external_user_ref,scopes_json,
        sync_cursor,status,last_synced_at FROM device_connections WHERE user_id=?""",
    "device_samples": """SELECT s.* FROM device_samples s JOIN device_connections c
        ON c.id=s.connection_id WHERE c.user_id=? ORDER BY s.local_date""",
    'device_body_sample_versions': '''SELECT h.* FROM device_body_sample_versions h
        JOIN device_connections c ON c.id=h.connection_id WHERE c.user_id=? ORDER BY h.sequence''',
    'device_body_sync_states': '''SELECT s.connection_id,s.record_type,s.revision,s.generation,s.status,s.pages,s.last_page_at
        FROM device_body_sync_states s JOIN device_connections c ON c.id=s.connection_id WHERE c.user_id=?''',
    'device_body_sync_seen': '''SELECT s.* FROM device_body_sync_seen s
        JOIN device_connections c ON c.id=s.connection_id WHERE c.user_id=?''',
    'device_body_sync_receipts': '''SELECT s.* FROM device_body_sync_receipts s
        JOIN device_connections c ON c.id=s.connection_id WHERE c.user_id=?''',
    "sync_conflicts": "SELECT * FROM sync_conflicts WHERE user_id=?",
    "food_scan_jobs": "SELECT * FROM food_scan_jobs WHERE user_id=?",
    "media_assets": "SELECT * FROM media_assets WHERE owner_user_id=?",
    "recommendation_sessions": "SELECT * FROM recommendation_sessions WHERE user_id=?",
    "recommendation_items": """SELECT i.* FROM recommendation_items i
        JOIN recommendation_sessions s ON s.id=i.session_id WHERE s.user_id=?""",
    "recommendation_feedback": "SELECT * FROM recommendation_feedback WHERE user_id=?",
    "chat_sessions": "SELECT * FROM chat_sessions WHERE user_id=?",
    "chat_messages": """SELECT m.* FROM chat_messages m JOIN chat_sessions s
        ON s.id=m.session_id WHERE s.user_id=?""",
    "agent_runs": "SELECT * FROM agent_runs WHERE user_id=?",
    "agent_tasks": "SELECT * FROM agent_tasks WHERE user_id=?",
    "diagnostic_reports": "SELECT * FROM diagnostic_reports WHERE user_id=?",
    "daily_energy_snapshots": "SELECT * FROM daily_energy_snapshots WHERE user_id=?",
    "audit_logs": "SELECT * FROM audit_logs WHERE user_id=?",
    # The demo has exactly one local user; outbox events have no user_id.
    "outbox_events": "SELECT * FROM outbox_events",
    'outbox_consumptions': 'SELECT * FROM outbox_consumptions',
}

EXPORT_GROUPS = {
    "profile": ("users", "profiles", 'profile_avatars', 'avatar_update_requests', "body_measurements", 'measurement_history_versions', "goals", "nutrition_targets",
                "user_allergies", "user_dietary_restrictions", "user_preferences",
                "dining_preferences", "training_profiles", 'user_plan_enrollments', 'plan_enrollment_requests', 'workout_calculation_inputs', 'metabolic_calibrations',
                'metabolic_calibration_meals', 'metabolic_calibration_measurements', 'metabolic_calibration_source_samples', 'profile_field_events'),
    "diet": ("meals", "meal_items", 'audit_logs', "water_logs", 'water_day_versions', 'metabolic_calibrations',
             'metabolic_calibration_meals', 'metabolic_calibration_measurements', 'metabolic_calibration_source_samples', 'nutrition_targets', 'profile_field_events'),
    "fitness": ("workout_sessions", "exercise_sets", "user_plan_enrollments", 'plan_enrollment_requests',
                "plan_session_instances",
                "device_connections", "device_samples", 'device_body_sample_versions', 'device_body_sync_states',
                'device_body_sync_seen', 'device_body_sync_receipts', "sync_conflicts", 'metabolic_calibrations',
                'metabolic_calibration_meals', 'metabolic_calibration_measurements', 'metabolic_calibration_source_samples', 'profile_field_events'),
    "agent": ("food_scan_jobs", "media_assets", "recommendation_sessions",
              "recommendation_items", "recommendation_feedback", "chat_sessions", "chat_messages", "agent_runs", "agent_tasks"),
    "analytics": ("diagnostic_reports", "daily_energy_snapshots"),
}

IMPACTS = {
    "diet": "清空四餐、餐食操作审计及饮水记录，以及使用这些摄入的校准快照和校准目标；同时清空相关 AI 与诊断。其他档案和运动保留；若原先使用校准，需重新校准或明确恢复活动系数估算。",
    "fitness": "清空运动、训练计划、设备连接及样本；导入的身体测量及引用它们的校准快照会清除。相关推荐、对话和诊断也会清空；被清除校准的目标需重新设置来源。",
    "agent": "清空识餐任务、推荐、对话、Agent 运行记录及诊断；已经确认的餐食和运动账本保留。",
    "profile": "重置基础资料、头像、目标、身体测量、饮食/训练偏好并断开设备；删除头像请求记录、运动估算中的体重依据及跟练计划中的训练偏好/伤痛快照，相关 AI 与分析记录清空；饮食和运动账本保留。",
    "all": "清空本地用户的全部个人数据并重建空白档案；公共食物、菜谱、训练计划和资讯库保留。",
}


def _category(value: str) -> str:
    require(isinstance(value, str) and value in IMPACTS, "数据类别无效")
    return value


def _tables_for_export(category: str) -> list[str]:
    if category == "all":
        return list(EXPORT_QUERIES)
    names = []
    if category == "profile":
        names += list(EXPORT_GROUPS["profile"])
        names += ["device_connections", "device_samples", 'device_body_sample_versions', 'device_body_sync_states',
                  'device_body_sync_seen', 'device_body_sync_receipts', "sync_conflicts"]
    elif category == "fitness":
        names += list(EXPORT_GROUPS["fitness"])
        # Device-derived measurements and targets can be invalidated by erasure.
        names += ["body_measurements", "nutrition_targets"]
    elif category == "diet":
        names += list(EXPORT_GROUPS["diet"])
    names += list(EXPORT_GROUPS["agent"] + EXPORT_GROUPS["analytics"])
    names += ['outbox_events', 'outbox_consumptions']
    return list(dict.fromkeys(names))


def _read_json_columns(row: dict) -> dict:
    for key, value in list(row.items()):
        if key.endswith("_json") and isinstance(value, str):
            try:
                row[key[:-5]] = json.loads(value)
                del row[key]
            except ValueError:
                pass
    return row


def _export_query(name: str, category: str) -> str:
    if name == 'audit_logs' and category == 'diet':
        return "SELECT * FROM audit_logs WHERE user_id=? AND entity_type='meal' ORDER BY rowid"
    if name == 'plan_enrollment_requests' and category == 'profile':
        return '''SELECT r.* FROM plan_enrollment_requests r JOIN user_plan_enrollments e ON e.id=r.enrollment_id
                  WHERE r.user_id=? AND e.training_snapshot_json IS NOT NULL'''
    if name == 'user_plan_enrollments' and category == 'profile':
        return 'SELECT * FROM user_plan_enrollments WHERE user_id=? AND training_snapshot_json IS NOT NULL'
    if name == 'profile_field_events' and category == 'profile':
        return "SELECT * FROM profile_field_events WHERE user_id=? AND field_key NOT LIKE 'privacy.%' AND field_key!='__privacy_initial'"
    if name == 'profile_field_events' and category == 'diet':
        return '''SELECT * FROM profile_field_events WHERE user_id=? AND
            (calibration_id IS NOT NULL OR target_id IN
             (SELECT id FROM nutrition_targets WHERE calibration_id IS NOT NULL))'''
    if name == 'profile_field_events' and category == 'fitness':
        return '''SELECT e.* FROM profile_field_events e WHERE e.user_id=? AND (
            e.connection_id IS NOT NULL OR e.measurement_id IN
            (SELECT b.id FROM body_measurements b JOIN device_samples s ON s.id=b.device_sample_id
             JOIN device_connections d ON d.id=s.connection_id WHERE d.user_id=e.user_id AND b.user_id=e.user_id)
            OR e.calibration_id IN (SELECT c.calibration_id FROM metabolic_calibration_measurements c
             JOIN body_measurements b ON b.id=c.measurement_id JOIN device_samples s ON s.id=b.device_sample_id
             JOIN device_connections d ON d.id=s.connection_id WHERE d.user_id=e.user_id AND b.user_id=e.user_id)
            OR e.target_id IN (SELECT t.id FROM nutrition_targets t WHERE t.user_id=e.user_id AND (
             t.measurement_id IN (SELECT b.id FROM body_measurements b JOIN device_samples s ON s.id=b.device_sample_id
                JOIN device_connections d ON d.id=s.connection_id WHERE d.user_id=e.user_id AND b.user_id=e.user_id)
             OR t.calibration_id IN (SELECT c.calibration_id FROM metabolic_calibration_measurements c
                JOIN body_measurements b ON b.id=c.measurement_id JOIN device_samples s ON s.id=b.device_sample_id
                JOIN device_connections d ON d.id=s.connection_id WHERE d.user_id=e.user_id AND b.user_id=e.user_id))))'''
    if category == 'diet' and name == 'nutrition_targets':
        return 'SELECT * FROM nutrition_targets WHERE user_id=? AND calibration_id IS NOT NULL'
    if category == 'fitness' and name == 'body_measurements':
        return '''SELECT b.* FROM body_measurements b JOIN device_samples s ON s.id=b.device_sample_id
            JOIN device_connections d ON d.id=s.connection_id WHERE b.user_id=? AND d.user_id=b.user_id'''
    if category == 'fitness' and name == 'nutrition_targets':
        return '''SELECT t.* FROM nutrition_targets t WHERE t.user_id=? AND (
            t.measurement_id IN (SELECT b.id FROM body_measurements b JOIN device_samples s ON s.id=b.device_sample_id
                JOIN device_connections d ON d.id=s.connection_id WHERE b.user_id=t.user_id AND d.user_id=t.user_id)
            OR t.calibration_id IN (SELECT c.calibration_id FROM metabolic_calibration_measurements c
                JOIN body_measurements b ON b.id=c.measurement_id JOIN device_samples s ON s.id=b.device_sample_id
                JOIN device_connections d ON d.id=s.connection_id WHERE b.user_id=t.user_id AND d.user_id=t.user_id))'''
    if category == 'fitness' and name in ('metabolic_calibrations', 'metabolic_calibration_meals', 'metabolic_calibration_measurements', 'metabolic_calibration_source_samples'):
        ids = '''SELECT DISTINCT c.calibration_id FROM metabolic_calibration_measurements c
            JOIN body_measurements b ON b.id=c.measurement_id JOIN device_samples s ON s.id=b.device_sample_id
            JOIN device_connections d ON d.id=s.connection_id WHERE b.user_id=? AND d.user_id=b.user_id'''
        column = 'id' if name == 'metabolic_calibrations' else 'calibration_id'
        return f'SELECT * FROM {name} WHERE {column} IN ({ids})'
    return EXPORT_QUERIES[name]


def export_data(category: str) -> dict:
    category = _category(category)
    with connect() as db:
        db.execute("BEGIN")
        tables = {}
        for name in _tables_for_export(category):
            args = () if name in ('outbox_events', 'outbox_consumptions') else (current_user_id(),)
            tables[name] = [_read_json_columns(dict(row)) for row in db.execute(_export_query(name, category), args)]
    return {"format": "nutripulse-personal-data-v1", "exported_at": utc_now(),
            "category": category, "tables": tables,
            "notes": ["这是本地数据库记录的 JSON 副本，不含访问令牌。",
                      "公共食品、训练计划和资讯库不属于个人数据，因此不在此文件中。"]}


def _counts(db, category: str) -> dict:
    if category == "all":
        names = list(EXPORT_QUERIES)
    elif category == "agent":
        names = list(EXPORT_GROUPS["agent"] + EXPORT_GROUPS["analytics"])
    elif category == "diet":
        names = list(EXPORT_GROUPS["diet"] + EXPORT_GROUPS["agent"] + EXPORT_GROUPS["analytics"])
    elif category == "fitness":
        names = list(EXPORT_GROUPS["fitness"] + EXPORT_GROUPS["agent"] + EXPORT_GROUPS["analytics"])
    else:
        names = list(EXPORT_GROUPS["profile"] +
                     ("device_connections", "device_samples", 'device_body_sample_versions', 'device_body_sync_states',
                      'device_body_sync_seen', 'device_body_sync_receipts', "sync_conflicts") +
                     EXPORT_GROUPS["agent"] + EXPORT_GROUPS["analytics"])
    names += ['outbox_events', 'outbox_consumptions']
    counts = {}
    for name in dict.fromkeys(names):
        query = _export_query(name, category)
        args = () if name in ('outbox_events', 'outbox_consumptions') else (current_user_id(),)
        counts[name] = db.execute(f"SELECT COUNT(*) FROM ({query})", args).fetchone()[0]
    if category == "fitness":
        counts["imported_body_measurements"] = db.execute("""SELECT COUNT(*) FROM body_measurements
            WHERE user_id=? AND device_sample_id IN (SELECT s.id FROM device_samples s
            JOIN device_connections c ON c.id=s.connection_id WHERE c.user_id=?)""",
            (current_user_id(), current_user_id())).fetchone()[0]
        counts['nutrition_targets'] = db.execute(f"SELECT COUNT(*) FROM ({_export_query('nutrition_targets', 'fitness')})",
                                                (current_user_id(),)).fetchone()[0]
    return counts


def deletion_preview(category: str) -> dict:
    category = _category(category)
    with connect() as db:
        counts = _counts(db, category)
    return {"category": category, "impact": IMPACTS[category], "counts": counts,
            "record_count": sum(counts.values()), "confirmation_phrase": f"DELETE_{category.upper()}",
            "recoverable": False}


def _clear_agent(db) -> None:
    db.execute('DELETE FROM agent_tasks WHERE user_id=?', (current_user_id(),))
    db.execute("DELETE FROM diagnostic_reports WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM food_scan_jobs WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM media_assets WHERE owner_user_id=?", (current_user_id(),))
    db.execute("DELETE FROM recommendation_feedback WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM recommendation_sessions WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM chat_sessions WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM agent_runs WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM agent_response_cache")
    db.execute("DELETE FROM daily_checkins WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM agent_memories WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM agent_traces WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM decision_cards WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM daily_energy_snapshots WHERE user_id=?", (current_user_id(),))


def _clear_devices(db) -> int:
    db.execute("DELETE FROM sync_conflicts WHERE user_id=?", (current_user_id(),))
    db.execute('''DELETE FROM nutrition_targets WHERE user_id=? AND measurement_id IN
        (SELECT b.id FROM body_measurements b JOIN device_samples s ON s.id=b.device_sample_id
         JOIN device_connections d ON d.id=s.connection_id WHERE d.user_id=b.user_id AND b.user_id=?)''', (current_user_id(), current_user_id()))
    imported = db.execute("""DELETE FROM body_measurements WHERE user_id=? AND device_sample_id IN
        (SELECT s.id FROM device_samples s JOIN device_connections c ON c.id=s.connection_id
         WHERE c.user_id=?)""", (current_user_id(), current_user_id())).rowcount
    db.execute("DELETE FROM device_connections WHERE user_id=?", (current_user_id(),))
    return imported


def _clear_fitness(db) -> bool:
    db.execute("DELETE FROM workout_sessions WHERE user_id=?", (current_user_id(),))
    db.execute("DELETE FROM user_plan_enrollments WHERE user_id=?", (current_user_id(),))
    removed_measurements = _clear_devices(db)
    return bool(removed_measurements)


def _clear_profile(db) -> None:
    _clear_devices(db)
    db.execute('DELETE FROM metabolic_calibrations WHERE user_id=?', (current_user_id(),))
    db.execute("DELETE FROM profile_field_events WHERE user_id=? AND field_key NOT LIKE 'privacy.%' AND field_key!='__privacy_initial'", (current_user_id(),))
    for table in ("nutrition_targets", "body_measurements", "goals", "user_allergies",
                  "user_dietary_restrictions", "user_preferences", "dining_preferences"):
        db.execute(f"DELETE FROM {table} WHERE user_id=?", (current_user_id(),))
    stamp = utc_now()
    db.execute('DELETE FROM avatar_update_requests WHERE user_id=?', (current_user_id(),))
    db.execute('''UPDATE profile_avatars SET image_base64=NULL,image_sha256=NULL,mime_type=NULL,width=NULL,height=NULL,
        revision=revision+1,updated_at=? WHERE user_id=?''', (stamp, current_user_id()))
    db.execute('DELETE FROM plan_enrollment_requests WHERE user_id=?', (current_user_id(),))
    db.execute('''UPDATE user_plan_enrollments SET training_snapshot_json=NULL,training_snapshot_cleared_at=?
                  WHERE user_id=? AND training_snapshot_json IS NOT NULL''', (stamp, current_user_id()))
    db.execute("""UPDATE profiles SET birth_date=NULL,formula_sex=NULL,height_cm=NULL,
        activity_level='light',occupation_activity=NULL,average_steps_per_day=NULL,
        activity_profile_source=NULL,activity_profile_updated_at=NULL,activity_profile_revision=activity_profile_revision+1,
        profile_version=profile_version+1,preferences_revision=preferences_revision+1,
        preferences_updated_at=?,updated_at=?,bmr_method='mifflin',manual_bmr_kcal=NULL,
        activity_factor_override=NULL,target_locks_json='{}',target_eligibility='unknown',
        target_eligibility_checked_at=NULL,tdee_method='activity',active_calibration_id=NULL WHERE user_id=?""", (stamp, stamp, current_user_id()))
    db.execute("UPDATE users SET display_name='我',updated_at=CURRENT_TIMESTAMP WHERE id=?", (current_user_id(),))
    db.execute("""UPDATE training_profiles SET level='beginner',days_per_week=3,
        session_minutes=45,active_kcal_goal=300,equipment_json='[]',limitations_json='[]',
        goal_type=NULL,equipment_confirmed=0,pain_notes=NULL,liked_exercises_json='[]',avoided_exercises_json='[]',
        revision=revision+1,updated_at=?
        WHERE user_id=?""", (stamp, current_user_id()))
    from app.application.profile.service import _profile_state
    from app.application.profile import provenance
    after = _profile_state(db)
    keys = [key for key, desc in after['_field_descriptions'].items()
            if desc['owner_id'] == current_user_id() and not key.startswith('privacy.')]
    provenance.record_changes(db, None, after, keys, 'system_reset')


def delete_data(category: str, confirmation_phrase: str, *, before_delete=None) -> dict:
    category = _category(category)
    require(confirmation_phrase == f"DELETE_{category.upper()}", "确认短语不匹配，未删除任何数据")
    if before_delete:
        before_delete()
    refresh_target = False
    with POLICY_LOCK:
        with transaction() as db:
            policy_version = policy_row(db)["version"] + 1
            counts = _counts(db, category)
            if category in ("diet", "fitness", "agent", "profile", "all"):
                _clear_agent(db)
            if category in ("diet", "all"):
                db.execute('DELETE FROM metabolic_calibrations WHERE user_id=?', (current_user_id(),))
                db.execute("DELETE FROM audit_logs WHERE user_id=? AND entity_type='meal'", (current_user_id(),))
                db.execute("DELETE FROM meals WHERE user_id=?", (current_user_id(),))
                db.execute("DELETE FROM water_logs WHERE user_id=?", (current_user_id(),))
                db.execute('DELETE FROM water_day_versions WHERE user_id=?', (current_user_id(),))
            if category in ("fitness", "all"):
                refresh_target = _clear_fitness(db) and category == "fitness"
            if category in ("profile", "all"):
                _clear_profile(db)
            if category == "all":
                db.execute("DELETE FROM audit_logs WHERE user_id=?", (current_user_id(),))
                db.execute("DELETE FROM users WHERE id=?", (current_user_id(),))
                db.execute("INSERT INTO users(id,display_name) VALUES (?, '我')", (current_user_id(),))
                db.execute("INSERT INTO profiles(user_id) VALUES (?)", (current_user_id(),))
                db.execute("INSERT INTO training_profiles(user_id) VALUES (?)", (current_user_id(),))
            # Single-user outbox can contain deleted entities and dates.
            db.execute("DELETE FROM outbox_events")
            if category == 'all':
                db.execute('INSERT INTO privacy_settings(user_id,version) VALUES (?,?)', (current_user_id(), policy_version))
            else:
                db.execute('UPDATE privacy_settings SET version=? WHERE user_id=?', (policy_version, current_user_id()))
        chat_memory.clear_all()
        transports = revoke_sharing_locked()
    close_revoked(transports)
    target_recalculated = None
    if refresh_target:
        from app.application.profile.service import _refresh_target_if_ready
        try:
            with transaction() as db:
                _refresh_target_if_ready(db)
            from app.application.profile.service import get_profile
            target_recalculated = get_profile()['target'] is not None
        except Exception as error:
            # Erasure has already committed; report the secondary failure
            # rather than misrepresenting the deletion as rolled back.
            log_failure("Target recalculation failed after fitness erasure", error)
            target_recalculated = False
    return {"category": category, "deleted_counts": counts,
            "deleted_at": utc_now(), "recoverable": False,
            "target_recalculated": target_recalculated}
