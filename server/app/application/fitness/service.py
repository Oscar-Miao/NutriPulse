from __future__ import annotations

import json
import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.domain.exercise import MET_BY_INTENSITY, estimate_activity
from app.domain.training import EQUIPMENT, TRAINING_GOALS, exercise_name as _exercise_name
from app.infrastructure.agent.sharing import POLICY_LOCK
from app.shared.resource_version import expected_version, resource_version
from app.application.fitness.conflicts import refresh_day
from app.infrastructure.db.database import connect, row_dict, transaction
from app.shared.errors import ApiError, require
from app.shared.util import current_user_id, as_json, new_id, number, today, utc_now, valid_date


WORKOUT_TYPES = set(MET_BY_INTENSITY) | {"custom"}


def estimate_workout(data: dict) -> dict:
    workout_type = str(data.get("workout_type") or "").strip()
    require(workout_type in MET_BY_INTENSITY, "自定义运动需手动填写热量")
    intensity = data.get("intensity", "moderate")
    require(isinstance(intensity, str) and intensity in ('low', 'moderate', 'high'), '运动强度无效')
    minutes = number(data.get("minutes"), "运动时长", 1, 1440)
    override = number(data["met_value"], "MET", 1, 25) if data.get("met_value") is not None else None
    with connect() as db:
        return _estimate_workout(db, workout_type, intensity, minutes, override)


def _estimate_workout(db, workout_type: str, intensity: str, minutes: float, override: float | None) -> dict:
    measurement = db.execute("""SELECT id,weight_kg,measured_at,source_type FROM current_body_measurements
        WHERE user_id=? AND measured_at_key IS NOT NULL
        ORDER BY measured_at_key DESC,sequence DESC LIMIT 1""", (current_user_id(),)).fetchone()
    require(measurement is not None, '请先记录带时区时间的体重，或手动填写消耗热量')
    weight = float(measurement['weight_kg'])
    estimated = estimate_activity(workout_type, intensity, weight, minutes, override)
    return {"workout_type": workout_type, "intensity": intensity, "minutes": minutes,
            "weight_kg": weight, "weight_source": "measurement",
            'calculation_inputs': {'weight_kg': weight, 'measurement_id': measurement['id'],
                'measured_at': measurement['measured_at'], 'measurement_source': measurement['source_type'],
                'minutes': minutes, 'met_value': estimated['met_value'],
                'calculation_version': estimated['calculation_version']},
            **estimated}


def workout_context() -> dict:
    with connect() as db:
        return {'version': resource_version(db, 0)}


def list_exercises() -> list[dict]:
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM exercises ORDER BY category,name")]


def _training_context(state: dict) -> dict:
    training = state['training']
    return {'version': training['version'], 'values': training,
            'goal_label': TRAINING_GOALS.get(training['goal_type']),
            'field_provenance': {key: value for key, value in state['_field_provenance'].items() if key.startswith('training.')},
            'notes': ([training['pain_notes']] if training['pain_notes'] else []) + training['limitations'],
            'notice': '自填伤痛与限制只供提醒，配置匹配不代表医学适用性；不生成医疗康复处方。'}


def _plan_match(db, plan: dict, training: dict) -> dict:
    required = json.loads(plan['required_equipment_json']) if plan['required_equipment_json'] is not None else None
    names = set()
    for row in db.execute('SELECT session_template_json FROM plan_days WHERE plan_id=?', (plan['id'],)):
        names.update(_exercise_name(value) for value in json.loads(row[0]))
    reasons = []
    if plan['matching_metadata_source'] is None or required is None:
        reasons.append('计划器械/目标匹配信息尚未核实')
    if not training['equipment_confirmed']:
        reasons.append('尚未确认器械是否可用（空列表不能推定为无器械）')
    unknown_equipment = sorted(set(training['equipment']) - set(EQUIPMENT))
    if unknown_equipment:
        reasons.append('原有器械名称未映射：' + '、'.join(unknown_equipment))
    if required is not None:
        missing = sorted(set(required) - set(training['equipment']))
        if missing:
            reasons.append('缺少模板器械：' + '、'.join(missing))
    if plan['matching_level'] is not None and training['level'] != plan['matching_level']:
        reasons.append('训练水平与模板不一致')
    if training['goal_type'] is not None and plan['training_goal'] != training['goal_type']:
        reasons.append('独立训练目标与模板不一致')
    if plan['days_per_week'] > training['days_per_week']:
        reasons.append('计划每周天数超过已填写可用天数')
    if plan['estimated_minutes'] > training['session_minutes']:
        reasons.append('模板估算时长超过已填写单次时长')
    avoided = sorted(names & set(training['avoided_exercises']))
    if avoided:
        reasons.append('模板含排斥动作：' + '、'.join(avoided))
    return {'matches': not reasons, 'reasons': reasons, 'required_equipment': required,
            'liked_matches': sorted(names & set(training['liked_exercises'])), 'avoided_matches': avoided,
            'training_version': training['version'], 'source': plan['matching_metadata_source'],
            'training_goal': plan['training_goal'], 'matching_level': plan['matching_level'],
            'notes': ([training['pain_notes']] if training['pain_notes'] else []) + training['limitations'],
            'notice': '仅匹配已填写配置，伤痛只作提醒，不代表医学适用性。'}


def list_plans(level: str | None = None, goal_type: str | None = None, personal: bool = False) -> list[dict]:
    require(type(personal) is bool, '个人计划筛选状态无效')
    if level is not None:
        require(level in ("beginner", "intermediate", "advanced"), "训练水平筛选无效")
    if goal_type is not None:
        require(goal_type in ("fat_loss", "maintenance", "muscle_gain", "recovery"), "目标筛选无效")
    filters = ["status='PUBLISHED'"]
    values = []
    if level is not None:
        filters.append("level=?")
        values.append(level)
    if goal_type is not None:
        filters.append("goal_type=?")
        values.append(goal_type)
    with connect() as db:
        db.execute('BEGIN')
        from app.application.profile.service import _profile_state
        training = _profile_state(db)['training']
        plans = [dict(r) for r in db.execute(
            f"SELECT * FROM training_plans WHERE {' AND '.join(filters)} ORDER BY code", values)]
        for plan in plans:
            plan["alternatives"] = json.loads(plan.pop("alternatives_json"))
            plan["days"] = [dict(r) for r in db.execute("SELECT * FROM plan_days WHERE plan_id=? AND week_no=1 ORDER BY day_no", (plan["id"],))]
            plan['profile_match'] = _plan_match(db, plan, training)
    selected = [plan for plan in plans if not personal or plan['profile_match']['matches']]
    return sorted(selected, key=lambda plan: (-len(plan['profile_match']['liked_matches']), plan['code']))


def enroll(plan_id: str, start_date: str | None = None, training_version: str | None = None,
           idempotency_key: str | None = None) -> dict:
    if training_version is not None:
        training_version = expected_version({'version': training_version})
    day = valid_date(start_date or today())
    if idempotency_key is not None:
        require(isinstance(idempotency_key, str) and re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', idempotency_key) is not None,
                '计划启用请求键无效')
    digest = hashlib.sha256(as_json({'plan_id': plan_id, 'start_date': day, 'training_version': training_version}).encode()).hexdigest()
    with POLICY_LOCK, transaction() as db:
        if idempotency_key is not None:
            old = db.execute('''SELECT r.input_hash,e.id,e.plan_id,e.start_date,e.status FROM plan_enrollment_requests r
                JOIN user_plan_enrollments e ON e.id=r.enrollment_id WHERE r.user_id=? AND r.request_key=?''',
                (current_user_id(), idempotency_key)).fetchone()
            if old is not None:
                if old['input_hash'] != digest:
                    raise ApiError('VERSION_CONFLICT', '同一计划启用请求键不能用于不同内容', 409)
                return {key: old[key] for key in ('id', 'plan_id', 'start_date', 'status')}
        from app.application.profile.service import _profile_state
        state = _profile_state(db)
        if training_version is not None and state['training']['version'] != training_version:
            raise ApiError('VERSION_CONFLICT', '训练配置已变化，请重新查看计划提示后再启用', 409)
        plan = db.execute("SELECT * FROM training_plans WHERE id=? AND status='PUBLISHED'", (plan_id,)).fetchone()
        if not plan:
            raise ApiError("NOT_FOUND", "训练计划不存在", 404)
        db.execute("""UPDATE user_plan_enrollments SET status='STOPPED',stopped_on=?
            WHERE user_id=? AND status='ACTIVE'""", (today(), current_user_id()))
        ident = new_id()
        snapshot = _training_context(state) | {'plan_match': _plan_match(db, dict(plan), state['training']), 'recorded_at': utc_now()}
        db.execute("""INSERT INTO user_plan_enrollments(id,user_id,plan_id,plan_version,start_date,training_snapshot_json)
            VALUES (?,?,?,?,?,?)""", (ident, current_user_id(), plan_id, plan["version"], day, as_json(snapshot)))
        _generate_schedule(db, ident, plan_id, day)
        if idempotency_key is not None:
            db.execute('INSERT INTO plan_enrollment_requests(user_id,request_key,input_hash,enrollment_id) VALUES (?,?,?,?)',
                       (current_user_id(), idempotency_key, digest, ident))
    return {"id": ident, "plan_id": plan_id, "start_date": day, "status": "ACTIVE"}


def _generate_schedule(db, enrollment_id: str, plan_id: str, start_date: str) -> None:
    start = date.fromisoformat(start_date)
    enrolled = db.execute("SELECT plan_version FROM user_plan_enrollments WHERE id=?",
                          (enrollment_id,)).fetchone()
    require(enrolled is not None, "跟练报名不存在")
    if enrolled[0] < 2:
        days = db.execute("""SELECT plan_day_id AS id,week_no,day_no,title,session_template_json
            FROM official_plan_template_history WHERE plan_id=? AND version=?
            ORDER BY week_no,day_no""", (plan_id, enrolled[0])).fetchall()
        if not days:
            raise ApiError("PLAN_TEMPLATE_MISSING", "旧版计划模板已丢失，请重新报名新版计划", 409)
    else:
        days = db.execute("""SELECT id,week_no,day_no,title,session_template_json FROM plan_days
            WHERE plan_id=? ORDER BY week_no,day_no""", (plan_id,)).fetchall()
    for day in days:
        scheduled = start + timedelta(days=(day["week_no"] - 1) * 7 + day["day_no"] - 1)
        session_id = new_id()
        db.execute("""INSERT INTO plan_session_instances(id,enrollment_id,plan_day_id,week_no,day_no,
            scheduled_date,title,template_json) VALUES (?,?,?,?,?,?,?,?)""",
            (session_id, enrollment_id, day["id"], day["week_no"], day["day_no"],
             scheduled.isoformat(), day["title"], day["session_template_json"]))
        # Old clients could attach only enrollment_id. Link a single unambiguous
        # completed workout from that scheduled date without guessing among many.
        legacy = db.execute("""SELECT id,end_at,workout_type,minutes FROM workout_sessions WHERE plan_instance_id=?
            AND local_date=? AND status='COMPLETED' AND plan_session_id IS NULL LIMIT 2""",
            (enrollment_id, scheduled.isoformat())).fetchall()
        if len(legacy) == 1:
            legacy_sets = [dict(row) for row in db.execute("""SELECT exercise_name,reps,duration_sec,completed_at FROM exercise_sets
                WHERE session_id=?""", (legacy[0]["id"],))]
            observed = [{"exercise_name": row["exercise_name"], "reps": row["reps"],
                         "duration_sec": row["duration_sec"],
                         "completed": row["completed_at"] is not None}
                        for row in legacy_sets]
            outcome = _plan_session_outcome(day["title"], json.loads(day["session_template_json"]),
                                            float(legacy[0]["minutes"]), observed)
            db.execute("UPDATE workout_sessions SET plan_session_id=? WHERE id=?", (session_id, legacy[0]["id"]))
            db.execute("""UPDATE plan_session_instances SET status=?,completed_at=? WHERE id=?""",
                       (outcome, legacy[0]["end_at"] or utc_now(), session_id))


def _session_dict(row) -> dict:
    session = dict(row)
    session['session_version'] = hashlib.sha256(as_json([session[key] for key in
        ('id', 'template_json', 'overrides_json', 'status')]).encode()).hexdigest()
    original = json.loads(session.pop("template_json"))
    replacements = json.loads(session.pop("overrides_json"))
    effective = list(original)
    exercise_replacements = []
    reschedule_events = []
    for change in replacements:
        if isinstance(change, dict) and "index" in change and "replacement" in change:
            idx = change["index"]
            if isinstance(idx, int) and 0 <= idx < len(effective):
                effective[idx] = change["replacement"]
            exercise_replacements.append(change)
        elif isinstance(change, dict):
            reschedule_events.append(change)
    session["exercises"] = effective
    session["original_exercises"] = original
    session["replacements"] = exercise_replacements
    if reschedule_events:
        session["elastic_reschedules"] = reschedule_events
    session["minimum_duration_minutes"] = _cardio_minimum_minutes(session["title"], effective)
    return session


def _cardio_minimum_minutes(title: str, prescriptions: list[str]) -> int | None:
    cardio_day = any(word in title for word in ("有氧", "间歇")) or any(
        "分钟" in item for item in prescriptions)
    if not cardio_day:
        return None
    minimum_minutes = 0
    for item in prescriptions:
        interval = re.search(r"(\d+)\s*分钟.*?\+\s*(\d+)\s*分钟.*?[×xX]\s*(\d+)", item)
        ordinary = re.search(r"(\d+)(?:\s*[-–]\s*\d+)?\s*分钟", item)
        if interval:
            minimum_minutes += (int(interval.group(1)) + int(interval.group(2))) * int(interval.group(3))
        elif ordinary:
            minimum_minutes += int(ordinary.group(1))
    return max(1, minimum_minutes)


def _plan_session_outcome(title: str, prescriptions: list[str],
                          minutes: float, sets: list[dict]) -> str:
    minimum_minutes = _cardio_minimum_minutes(title, prescriptions)
    if minimum_minutes is not None:
        return "COMPLETED" if minutes >= minimum_minutes else "PARTIAL"
    required: dict[tuple[str, bool], tuple[int, int]] = {}
    for item in prescriptions:
        match = re.match(r"^(.*?)\s+(\d+)[×xX](\d+)(?:[-–]\d+)?.*$", item)
        name = _exercise_name(item)
        count, minimum = (int(match.group(2)), int(match.group(3))) if match else (1, 1)
        timed = re.search(r"\d+\s*秒(?:/侧)?$", item) is not None
        key = (name, timed)
        prior_count, prior_minimum = required.get(key, (0, minimum))
        required[key] = (prior_count + count, max(prior_minimum, minimum))
    completed = {}
    for item in sets:
        name = item["exercise_name"]
        timed = item.get("duration_sec") is not None
        key = (name, timed)
        measured = int(item.get("duration_sec") or 0) if timed else int(item.get("reps") or 0)
        if item["completed"] and key in required and measured >= required[key][1]:
            completed[key] = completed.get(key, 0) + 1
    return "COMPLETED" if required and all(completed.get(key, 0) >= count
                                             for key, (count, _) in required.items()) else "PARTIAL"


def active_plan(day: str | None = None) -> dict | None:
    day = valid_date(day or today())
    with connect() as db:
        plan = row_dict(db.execute("""SELECT e.*,p.name,p.code,p.level,p.weeks,p.days_per_week,p.alternatives_json
            FROM user_plan_enrollments e
            JOIN training_plans p ON p.id=e.plan_id WHERE e.user_id=? AND e.status='ACTIVE'
            ORDER BY e.created_at DESC LIMIT 1""", (current_user_id(),)).fetchone())
        exists = db.execute("SELECT 1 FROM plan_session_instances WHERE enrollment_id=? LIMIT 1",
                            (plan["id"],)).fetchone() if plan else None
    if plan is None:
        return None
    if exists is None:  # Backfill enrollments made before migration 005.
        with transaction() as db:
            if db.execute("SELECT 1 FROM plan_session_instances WHERE enrollment_id=? LIMIT 1",
                          (plan["id"],)).fetchone() is None:
                _generate_schedule(db, plan["id"], plan["plan_id"], plan["start_date"])
    with connect() as db:
        from app.application.profile.service import _profile_state
        current_training = _training_context(_profile_state(db))
        rows = [_session_dict(row) for row in db.execute("""SELECT id,week_no,day_no,scheduled_date,title,
            template_json,overrides_json,status,completed_at FROM plan_session_instances
            WHERE enrollment_id=? ORDER BY scheduled_date""", (plan["id"],))]
    for row in rows:
        row['training_context'] = current_training
        names = {_exercise_name(value) for value in row['exercises']}
        suggestions = []
        for value in json.loads(plan['alternatives_json']):
            if '→' not in value:
                continue
            original, replacement = value.split('→', 1)
            if original in names and replacement not in current_training['values']['avoided_exercises']:
                suggestions.append({'from': original, 'replacement_name': replacement,
                    'liked': replacement in current_training['values']['liked_exercises'], 'source': 'official-template-alternative'})
        row['replacement_suggestions'] = sorted(suggestions, key=lambda item: (not item['liked'], item['from'], item['replacement_name']))
    plan.pop('alternatives_json')
    saved_training = plan.pop('training_snapshot_json')
    plan['training_snapshot'] = json.loads(saved_training) if saved_training is not None else None
    plan['current_training_context'] = current_training
    today_session = next((row for row in rows if row["scheduled_date"] == day), None)
    next_session = next((row for row in rows if row["scheduled_date"] >= day
                         and row["status"] == "SCHEDULED"), None)
    elapsed = (date.fromisoformat(day) - date.fromisoformat(plan["start_date"])).days
    current_week = max(1, min(plan["weeks"], elapsed // 7 + 1))
    plan["progress"] = {"total": len(rows),
                        "completed": sum(row["status"] == "COMPLETED" for row in rows),
                        "partial": sum(row["status"] == "PARTIAL" for row in rows),
                        "current_week": current_week}
    plan["today_session"] = today_session
    plan["next_session"] = next_session
    plan["week_sessions"] = [row for row in rows if row["week_no"] == current_week]
    return plan


def stop_active_plan() -> dict:
    plan = active_plan()
    if not plan:
        raise ApiError("NOT_FOUND", "当前没有正在跟练的计划", 404)
    with transaction() as db:
        stopped_on = today()
        db.execute("""UPDATE user_plan_enrollments SET status='STOPPED',stopped_on=?
            WHERE id=? AND user_id=?""", (stopped_on, plan["id"], current_user_id()))
    return {"id": plan["id"], "status": "STOPPED", "stopped_on": stopped_on}


def replace_plan_exercise(session_id: str, data: dict) -> dict:
    training_version = expected_version({'version': data['training_version']}) if 'training_version' in data else None
    index = data.get("index")
    require(type(index) is int and index >= 0, "请选择有效的计划动作")
    replacement = str(data.get("replacement") or "").strip()
    reason = str(data.get("reason") or "").strip()
    require(1 <= len(replacement) <= 100, "替换动作需为 1-100 字")
    require(2 <= len(reason) <= 200, "请填写 2-200 字的替换原因")
    with transaction() as db:
        from app.application.profile.service import _profile_state
        training = _training_context(_profile_state(db))
        if training_version is not None and training_version != training['version']:
            raise ApiError('VERSION_CONFLICT', '训练偏好已变化，请重新查看动作提示后再替换', 409)
        row = db.execute("""SELECT s.* FROM plan_session_instances s
            JOIN user_plan_enrollments e ON e.id=s.enrollment_id
            WHERE s.id=? AND e.user_id=? AND e.status='ACTIVE'""", (session_id, current_user_id())).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "正在跟练的计划训练不存在", 404)
        require(row["status"] == "SCHEDULED", "已完成的计划训练不能修改")
        session = _session_dict(row)
        require(index < len(session["exercises"]), "计划动作序号无效")
        current = session["exercises"][index]
        require(replacement != current, "替换动作不能与当前动作相同")
        history = session["replacements"]
        history.append({"index": index, "from": current, "replacement": replacement,
                        "reason": reason, "created_at": utc_now(), 'training_version': training['version']})
        db.execute("UPDATE plan_session_instances SET overrides_json=? WHERE id=?",
                   (as_json(history), session_id))
        return _session_dict(db.execute("SELECT * FROM plan_session_instances WHERE id=?",
                                        (session_id,)).fetchone()) | {'training_context': training}


def create_workout(data: dict, idempotency_key: str | None = None) -> dict:
    version = expected_version(data)
    require(isinstance(idempotency_key, str) and
            re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', idempotency_key) is not None, '请提交本次运动的有效请求键')
    require(data.keys() <= {'version', 'local_date', 'workout_type', 'intensity', 'custom_name', 'minutes',
            'kcal', 'met_value', 'sets', 'plan_session_id', 'plan_instance_id', 'session_version', 'start_at', 'end_at'},
            '运动请求字段无效')
    day = valid_date(data.get("local_date") or today())
    workout_type = data.get('workout_type')
    require(isinstance(workout_type, str) and workout_type in WORKOUT_TYPES, "运动类型无效")
    intensity = data.get("intensity", "moderate") if workout_type != "custom" else None
    require(workout_type == 'custom' or isinstance(intensity, str) and intensity in ("low", "moderate", "high"), "运动强度无效")
    custom_name = data.get('custom_name') if workout_type == 'custom' else None
    if workout_type == "custom":
        require(isinstance(custom_name, str) and 1 <= len(custom_name.strip()) <= 100, "请填写自定义运动名称")
        custom_name = custom_name.strip()
        require(data.get("kcal") is not None, "自定义运动需要填写消耗热量")
    for key in ('minutes', 'kcal', 'met_value'):
        require(data.get(key) is None or type(data[key]) in (int, float), '运动时长、热量与 MET 须为数字')
    minutes = number(data.get("minutes"), "运动时长", 1, 1440)
    if data.get("kcal") is not None:
        kcal = number(data["kcal"], "运动消耗", 0, 10000)
        kcal_source = "MANUAL"
        met = None
        calculation_version = "manual-v1"
    else:
        override = number(data['met_value'], 'MET', 1, 25) if data.get('met_value') is not None else None
    sets = data.get("sets", [])
    require(isinstance(sets, list) and len(sets) <= 100, "训练组列表无效")
    validated_sets = []
    set_keys = set()
    for index, item in enumerate(sets):
        require(isinstance(item, dict), "训练组无效")
        require(item.keys() <= {'exercise_id', 'exercise_name', 'set_no', 'reps', 'duration_sec', 'weight_kg', 'completed', 'rpe', 'rir'},
                '训练组字段无效')
        require(isinstance(item.get('exercise_name'), str), '动作名称须为文本')
        name = item['exercise_name'].strip()
        require(1 <= len(name) <= 100, "动作名称无效")
        require(item.get('exercise_id') is None or isinstance(item['exercise_id'], str), '动作标识无效')
        for key in ('set_no', 'reps', 'duration_sec', 'weight_kg', 'rpe', 'rir'):
            require(item.get(key) is None or type(item[key]) in (int, float), '训练组次数、时长、重量与强度须为数字')
        set_no_value = number(item.get("set_no", index + 1), "组号", 1, 100)
        reps_value = number(item.get("reps", 0), "次数", 0, 1000)
        duration_value = number(item["duration_sec"], "持续秒数", 1, 3600) \
            if item.get("duration_sec") is not None else None
        require(set_no_value.is_integer() and reps_value.is_integer() and
                (duration_value is None or duration_value.is_integer()),
                "组号、次数与持续秒数必须是整数")
        set_no = int(set_no_value)
        require((name, set_no) not in set_keys, '同一动作的组号不能重复')
        set_keys.add((name, set_no))
        reps = int(reps_value)
        duration_sec = int(duration_value) if duration_value is not None else None
        require(not (reps > 0 and duration_sec is not None), "次数与持续秒数只能填写一种")
        # A null/missing load means a bodyweight exercise, not a measured 0 kg load.
        weight_kg = number(item["weight_kg"], "重量", 0, 1000) \
            if item.get("weight_kg") is not None else None
        completed = item.get("completed", True)
        require(type(completed) is bool, '训练组完成状态须为布尔值')
        require(not completed or reps > 0 or duration_sec is not None,
                "已完成组须填写次数或持续秒数")
        rpe = number(item["rpe"], "主观强度 RPE", 0, 10) if item.get("rpe") is not None else None
        rir = number(item["rir"], "保留次数 RIR", 0, 10) if item.get("rir") is not None else None
        validated_sets.append({"id": new_id(), "exercise_id": item.get("exercise_id"),
                               "exercise_name": name, "set_no": set_no, "weight_kg": weight_kg,
                               "reps": reps, "duration_sec": duration_sec, "rpe": rpe, "rir": rir,
                               "completed": completed,
                               "volume": round(weight_kg * reps, 1) if completed and weight_kg is not None else 0.0})
    session_id = data.get("plan_session_id")
    require(session_id is None or isinstance(session_id, str), "计划训练标识无效")
    session_version = data.get('session_version')
    require(session_id is None and session_version is None or session_id is not None and
            isinstance(session_version, str) and re.fullmatch('[0-9a-f]{64}', session_version) is not None,
            '跟练记录须提交查看处方时的计划日版本')
    require(session_id is not None or data.get("plan_instance_id") is None,
            "计划训练必须指定计划日实例")
    start_raw, end_raw = data.get("start_at"), data.get("end_at")
    require((start_raw is None) == (end_raw is None), "训练开始和结束时间需同时填写")
    if start_raw is not None:
        try:
            start = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00"))
            end = datetime.fromisoformat(str(end_raw).replace("Z", "+00:00"))
            require(start.tzinfo is not None and end.tzinfo is not None, "训练时间必须包含时区")
            start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        except ValueError as error:
            raise ApiError("VALIDATION_ERROR", "训练时间格式无效") from error
        require(0 < (end - start).total_seconds() <= 86400, "训练时间窗无效")
    else:
        end = datetime.now(timezone.utc)
        start = end - timedelta(minutes=minutes)
    with connect() as db:
        timezone_name = db.execute("SELECT timezone FROM users WHERE id=?", (current_user_id(),)).fetchone()[0]
    try:
        local_zone = ZoneInfo(timezone_name)
    except (ValueError, KeyError):
        local_zone = ZoneInfo("Asia/Shanghai")
    if start_raw is not None:
        require(start.astimezone(local_zone).date().isoformat() == day and
                (end - timedelta(microseconds=1)).astimezone(local_zone).date().isoformat() == day,
                "跨日训练需拆分为各自然日记录")
    elif start.astimezone(local_zone).date().isoformat() != day:
        # Historical/future or midnight-spanning entries lack an asserted
        # interval; preserve their duration but do not pretend to know overlap.
        start = end
    start_at = start.isoformat()
    end_at = end.isoformat()
    input_hash = hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                          separators=(',', ':')).encode()).hexdigest()
    ident = new_id()
    with POLICY_LOCK, transaction() as db:
        if version != resource_version(db, 0):
            raise ApiError('VERSION_CONFLICT', '个人数据或隐私设置已变化，旧运动请求不能重新写入，请核对账本', 409)
        # Recheck under the write lock: concurrent retries must return the
        # committed workout before plan-session state validation runs.
        old = db.execute('SELECT id,request_hash FROM workout_sessions WHERE user_id=? AND idempotency_key=?',
                         (current_user_id(), idempotency_key)).fetchone()
        if old:
            if old['request_hash'] != input_hash:
                raise ApiError('VERSION_CONFLICT', '同一运动请求键不能用于不同内容；历史未知请求也不能重放', 409)
            return get_workout(old['id'])
        calculation_inputs = None
        if data.get('kcal') is None:
            estimate = _estimate_workout(db, workout_type, intensity, minutes, override)
            met, kcal = estimate['met_value'], estimate['kcal']
            kcal_source, calculation_version = 'MET', estimate['calculation_version']
            calculation_inputs = estimate['calculation_inputs']
        enrollment_id = None
        if session_id is not None:
            scheduled = db.execute("""SELECT s.id,s.enrollment_id,s.scheduled_date,s.status,s.title,s.template_json,
                s.overrides_json,e.status AS enrollment_status
                FROM plan_session_instances s JOIN user_plan_enrollments e ON e.id=s.enrollment_id
                WHERE s.id=? AND e.user_id=?""", (session_id, current_user_id())).fetchone()
            if scheduled is None:
                raise ApiError("NOT_FOUND", "计划训练不存在", 404)
            require(scheduled["enrollment_status"] == "ACTIVE", "该跟练计划已停止")
            require(scheduled["scheduled_date"] == day, "训练日期与计划日不一致")
            require(scheduled["status"] == "SCHEDULED", "该计划训练已经完成")
            enrollment_id = scheduled["enrollment_id"]
            require(data.get("plan_instance_id") in (None, enrollment_id), "计划报名标识不一致")
            session = _session_dict(scheduled)
            if session_version != session['session_version']:
                raise ApiError('VERSION_CONFLICT', '计划日处方或状态已变化，请核对最新处方，原记录不会自动改写', 409)
            effective = session['exercises']
            allowed = {_exercise_name(item) for item in effective}
            require(all(item["exercise_name"] in allowed for item in validated_sets),
                    "训练动作不在当前计划日中；请先替换动作并记录原因")
            session_outcome = _plan_session_outcome(scheduled["title"], effective,
                                                    minutes, validated_sets)
        db.execute("""INSERT INTO workout_sessions(id,user_id,local_date,start_at,end_at,workout_type,status,
            minutes,met_value,kcal,kcal_source,plan_instance_id,idempotency_key,custom_name,plan_session_id,
            intensity,calculation_version,request_hash,calculation_inputs_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ident, current_user_id(), day, start_at, end_at,
             workout_type, "COMPLETED", minutes, met, kcal, kcal_source, enrollment_id, idempotency_key,
             custom_name, session_id, intensity, calculation_version, input_hash,
             as_json(calculation_inputs) if calculation_inputs is not None else None))
        for item in validated_sets:
            db.execute("""INSERT INTO exercise_sets(id,session_id,exercise_id,exercise_name,set_no,weight_kg,
                reps,duration_sec,rpe,rir,completed_at,volume) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item["id"], ident, item["exercise_id"], item["exercise_name"], item["set_no"],
                 item["weight_kg"], item["reps"], item["duration_sec"], item["rpe"], item["rir"],
                 utc_now() if item["completed"] else None, item["volume"]))
        if session_id is not None:
            db.execute("""UPDATE plan_session_instances SET status=?,completed_at=?
                WHERE id=? AND status='SCHEDULED'""", (session_outcome, utc_now(), session_id))
        db.execute("INSERT INTO outbox_events(id,event_type,aggregate_id,payload_json) VALUES (?,?,?,?)",
                   (new_id(), "WorkoutCompleted", ident, as_json({"local_date": day, "kcal": kcal})))
        refresh_day(db, day)
    return get_workout(ident)


def get_workout(ident: str) -> dict:
    with connect() as db:
        workout = row_dict(db.execute("SELECT * FROM workout_sessions WHERE id=? AND user_id=?", (ident, current_user_id())).fetchone())
        if not workout:
            raise ApiError("NOT_FOUND", "运动记录不存在", 404)
        workout["sets"] = [dict(r) for r in db.execute("SELECT * FROM exercise_sets WHERE session_id=? ORDER BY rowid", (ident,))]
        if workout["plan_session_id"]:
            plan_day = db.execute("SELECT title FROM plan_session_instances WHERE id=?",
                                  (workout["plan_session_id"],)).fetchone()
            workout["plan_session_title"] = plan_day["title"] if plan_day else None
    workout["total_volume"] = round(sum(float(item["volume"]) for item in workout["sets"]), 1)
    workout.pop('request_hash')
    inputs = workout.pop('calculation_inputs_json')
    workout['calculation_inputs'] = json.loads(inputs) if inputs is not None else None
    return workout


def list_workouts(day: str) -> list[dict]:
    valid_date(day)
    with connect() as db:
        ids = [r[0] for r in db.execute("SELECT id FROM workout_sessions WHERE user_id=? AND local_date=? ORDER BY created_at DESC", (current_user_id(), day))]
    return [get_workout(ident) for ident in ids]
