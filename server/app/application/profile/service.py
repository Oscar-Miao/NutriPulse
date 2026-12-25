from __future__ import annotations

import hashlib
import base64
import json
import re
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal

from app.domain.metabolism import ACTIVITY_FACTORS, GOAL_ADJUSTMENTS, allocate_targets, mifflin_bmr
from app.domain.dietary import (ALLERGENS, ALLERGEN_ALIASES, SEVERITIES, RESTRICTIONS,
    RESTRICTION_ALIASES, CUISINES, SPICE_LEVELS, SCENARIOS, FLAVORS)
from app.domain.training import TRAINING_GOALS, EQUIPMENT, exercise_name
from app.infrastructure.db.database import connect, row_dict, transaction
from app.infrastructure.agent.sharing import POLICY_LOCK
from app.application.profile.targets import target_on, targets_in_range
from app.application.profile import provenance, measurement_review, avatar
from app.shared.errors import ApiError, require
from app.shared.resource_version import expected_version, resource_version
from app.shared.measurement_time import measurement_time_key
from app.shared.util import current_user_id, as_json, json_value, new_id, number, today, utc_now, valid_date, valid_timestamp


def _age(birth_date: str, on: date) -> int:
    born = date.fromisoformat(birth_date)
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def get_profile(*, include_avatar_image: bool = False) -> dict:
    with connect() as db:
        db.execute('BEGIN')
        state = {key: value for key, value in _profile_state(db).items() if not key.startswith('_')}
        state['height_review_rule'] = dict(measurement_review.HEIGHT_RULE)
        if include_avatar_image:
            state['avatar'] = avatar._current(db)
        if state['target']:
            state['target']['inputs'] = {key: value for key, value in state['target']['inputs'].items()
                                        if key != 'field_provenance'}
        if state['measurement']:
            records = measurement_review.records(db)
            current = next(row for row in records['rows'] if row['id'] == state['measurement']['id'])
            state['measurement_review'] = measurement_review.evaluate(current, records)
        return state


def _profile_state(db) -> dict:
    profile = row_dict(db.execute("""SELECT u.id, u.display_name, u.timezone, p.birth_date,
        p.formula_sex, p.height_cm, p.activity_level,p.occupation_activity,p.average_steps_per_day,
        p.activity_profile_source,p.activity_profile_updated_at,p.activity_profile_revision,
        p.profile_version, p.preferences_revision, p.preferences_updated_at, p.updated_at,
        p.bmr_method,p.manual_bmr_kcal,p.activity_factor_override,p.target_locks_json,
        p.target_eligibility,p.target_eligibility_checked_at,p.tdee_method,p.active_calibration_id
        FROM users u JOIN profiles p ON p.user_id=u.id WHERE u.id=?""", (current_user_id(),)).fetchone())
    measurement = row_dict(db.execute("SELECT * FROM current_body_measurements WHERE user_id=? ORDER BY measured_at_key DESC,sequence DESC LIMIT 1", (current_user_id(),)).fetchone())
    goal = row_dict(db.execute("SELECT * FROM goals WHERE user_id=? AND status='ACTIVE'", (current_user_id(),)).fetchone())
    current_day = today(profile["timezone"])
    target = target_on(targets_in_range(db, current_day, current_day), current_day)
    allergy_rows = list(db.execute('SELECT allergen_code,severity FROM user_allergies WHERE user_id=? AND active=1 ORDER BY allergen_code', (current_user_id(),)))
    allergies = [r['allergen_code'] for r in allergy_rows]
    allergy_severities = {r['allergen_code']: r['severity'] for r in allergy_rows}
    restrictions = [r[0] for r in db.execute("SELECT restriction_code FROM user_dietary_restrictions WHERE user_id=? AND active=1", (current_user_id(),))]
    supported = set(ALLERGENS) | set(RESTRICTIONS) | {row[0] for row in db.execute('SELECT id FROM food_items')}
    dietary_review_issues = sorted((set(restrictions) - supported) | (set(allergies) - ALLERGENS.keys()))
    preferences = [dict(r) for r in db.execute("SELECT category,value_code,weight FROM user_preferences WHERE user_id=? AND active=1", (current_user_id(),))]
    dining = row_dict(db.execute("""SELECT max_cost_cny,max_cook_minutes,flavor_codes_json,flavor_weights_json,
        preferred_scenario FROM dining_preferences WHERE user_id=?""", (current_user_id(),)).fetchone())
    training = row_dict(db.execute("SELECT * FROM training_profiles WHERE user_id=?", (current_user_id(),)).fetchone())
    profile['version'] = resource_version(db, profile['profile_version'])
    profile['activity_profile_version'] = resource_version(db, profile.pop('activity_profile_revision'))
    preferences_version = resource_version(db, profile.pop('preferences_revision'))
    preferences_updated_at = profile.pop('preferences_updated_at')
    training['version'] = resource_version(db, training.pop('revision'))
    metabolism = {key: profile.pop(key) for key in ('bmr_method', 'manual_bmr_kcal', 'activity_factor_override',
                                                  'target_eligibility', 'target_eligibility_checked_at',
                                                  'tdee_method', 'active_calibration_id')}
    calibration = row_dict(db.execute('''SELECT id,period_start,period_end,tdee_kcal,method_version,
        source_fingerprint,created_at FROM metabolic_calibrations WHERE id=? AND user_id=?''',
                                     (metabolism['active_calibration_id'], current_user_id())).fetchone())
    metabolism.update({'locked_fields': json_value(profile.pop('target_locks_json'), {}),
                       'version': profile['version'], 'updated_at': profile['updated_at']})
    if dining:
        dining["flavors"] = json_value(dining.pop("flavor_codes_json"), [])
        dining['flavor_weights'] = json.loads(dining.pop('flavor_weights_json'))
    else:
        dining = {"max_cost_cny": None, "max_cook_minutes": None,
                  "flavors": [], 'flavor_weights': {}, "preferred_scenario": "self_cook"}
    if training:
        training["equipment"] = json_value(training.pop("equipment_json"), [])
        training["limitations"] = json_value(training.pop("limitations_json"), [])
        training['liked_exercises'] = json.loads(training.pop('liked_exercises_json'))
        training['avoided_exercises'] = json.loads(training.pop('avoided_exercises_json'))
        training['equipment_confirmed'] = bool(training['equipment_confirmed'])
    if target:
        target["inputs"] = json_value(target.pop("input_snapshot_json", None), {})
        target['locked_fields'] = json_value(target.pop('locked_fields_json'), {})
    return provenance.attach(db, {"profile": profile, "avatar": avatar.metadata(db), "measurement": measurement, "goal": goal, "target": target,
            'measurement_time_status': 'not_recorded' if measurement is None else
                'known' if measurement['measured_at_key'] is not None else 'unknown',
            "allergies": allergies, 'allergy_severities': allergy_severities,
            "restrictions": restrictions, "preferences": preferences,
            'dietary_review_issues': dietary_review_issues,
            "dining": dining,
            "training": training, "preferences_version": preferences_version,
            'preferences_updated_at': preferences_updated_at, 'metabolism': metabolism,
            'measurements_version': resource_version(db, 0), 'calibration': calibration})


def update_profile(data: dict) -> dict:
    version = expected_version(data)
    fields = {'display_name', 'birth_date', 'formula_sex', 'height_cm', 'activity_level',
              'occupation_activity', 'average_steps_per_day'}
    require(data.keys() <= fields | {'version', 'height_reviewed'}, '基础资料请求字段无效')
    if 'height_reviewed' in data:
        require(type(data['height_reviewed']) is bool, '身高录入复核须为布尔值')
    changes = {key: data[key] for key in fields if key in data}
    if 'display_name' in changes:
        require(isinstance(changes['display_name'], str), '昵称须为文本')
        changes['display_name'] = changes['display_name'].strip()
        require(1 <= len(changes['display_name']) <= 40, '昵称需在 1-40 字之间')
    if changes.get('birth_date') is not None:
        valid_date(changes['birth_date'])
    if 'formula_sex' in changes:
        require(changes['formula_sex'] in (None, 'male', 'female'), '公式性别无效')
    if changes.get('height_cm') is not None:
        require(type(changes['height_cm']) is not bool, '身高须为数字')
        changes['height_cm'] = number(changes['height_cm'], '身高', 100, 230)
    if 'activity_level' in changes:
        require(changes['activity_level'] in ('sedentary', 'light', 'moderate', 'high', 'very_high'), '活动等级无效')
    if 'occupation_activity' in changes:
        require(changes['occupation_activity'] is None or isinstance(changes['occupation_activity'], str) and
                changes['occupation_activity'] in ('seated', 'standing', 'walking', 'physical', 'mixed'), '职业活动类别无效')
    if changes.get('average_steps_per_day') is not None:
        steps = changes['average_steps_per_day']
        require(type(steps) in (int, float), '平均步数须为数字')
        steps = number(steps, '平均步数', 0, 1_000_000)
        require(steps.is_integer(), '平均步数须为整数')
        changes['average_steps_per_day'] = int(steps)
    with POLICY_LOCK, transaction() as db:
        previous = _profile_state(db)
        p = previous['profile']
        if p['version'] != version:
            raise ApiError('VERSION_CONFLICT', '基础资料已变化，请读取最新资料后再编辑', 409)
        height = changes.get('height_cm')
        if height is not None and p['height_cm'] is not None and \
                abs(height - p['height_cm']) >= measurement_review.HEIGHT_RULE['difference_cm'] and data.get('height_reviewed') is not True:
            raise ApiError('MEASUREMENT_REVIEW_REQUIRED', '身高改动触发录入复核，请核对原身高与本次厘米数值后明确确认', 409)
        activity_changed = any(changes[key] != p[key]
                               for key in changes.keys() & {'activity_level', 'occupation_activity', 'average_steps_per_day'})
        merged = p | changes
        birth_date, formula_sex, height = merged['birth_date'], merged['formula_sex'], merged['height_cm']
        if birth_date is not None:
            age = _age(birth_date, date.fromisoformat(today(p['timezone'])))
            require(18 <= age <= 120, '当前版本只支持 18-120 岁用户')
        _, missing = _goal_inputs(previous | {'profile': merged}, previous['goal']['goal_type'] if previous['goal'] else None)
        require(not (previous['goal'] and previous['target']) or not missing,
                '现有营养目标生效期间不能清空当前算法需要的资料')
        stamp = utc_now()
        db.execute('UPDATE users SET display_name=?,updated_at=? WHERE id=?', (merged['display_name'], stamp, current_user_id()))
        db.execute('''UPDATE profiles SET birth_date=?,formula_sex=?,height_cm=?,activity_level=?,
            occupation_activity=?,average_steps_per_day=?,activity_profile_source=?,activity_profile_updated_at=?,
            activity_profile_revision=activity_profile_revision+?,
            profile_version=profile_version+1,updated_at=? WHERE user_id=?''',
                   (birth_date, formula_sex, height, merged['activity_level'],
                    merged['occupation_activity'], merged['average_steps_per_day'],
                    'user_reported' if activity_changed else p['activity_profile_source'],
                    stamp if activity_changed else p['activity_profile_updated_at'],
                    int(activity_changed), stamp, current_user_id()))
        provenance.record_changes(db, previous, _profile_state(db), ('profile.' + key for key in changes), 'manual')
        _refresh_target_if_ready(db)
    return get_profile()


def _training_catalog(db) -> dict:
    names = {row[0] for row in db.execute('SELECT name FROM exercises')}
    for row in db.execute('''SELECT d.session_template_json FROM plan_days d JOIN training_plans p ON p.id=d.plan_id
                            WHERE p.status='PUBLISHED' '''):
        names.update(exercise_name(value) for value in json.loads(row[0]))
    for row in db.execute("SELECT alternatives_json FROM training_plans WHERE status='PUBLISHED'"):
        for value in json.loads(row[0]):
            if '→' in value:
                names.add(exercise_name(value.split('→', 1)[1]))
    for row in db.execute('''SELECT s.overrides_json FROM plan_session_instances s JOIN user_plan_enrollments e
                            ON e.id=s.enrollment_id WHERE e.user_id=?''', (current_user_id(),)):
        for value in json.loads(row[0] or '[]'):
            if isinstance(value, dict) and value.get('replacement'):
                names.add(exercise_name(value['replacement']))
    names.update(row[0] for row in db.execute('''SELECT DISTINCT s.exercise_name FROM exercise_sets s
        JOIN workout_sessions w ON w.id=s.session_id WHERE w.user_id=?''', (current_user_id(),)))
    return {'goals': TRAINING_GOALS, 'equipment': list(EQUIPMENT), 'exercises': sorted(names)}


def training_catalog() -> dict:
    with connect() as db:
        return _training_catalog(db)


def set_training_profile(data: dict) -> dict:
    version = expected_version(data)
    fields = set(provenance.TRAINING_FIELDS)
    require(data.keys() <= fields | {'version'}, '训练偏好请求字段无效')
    changes = {key: data[key] for key in fields if key in data}
    if 'level' in changes:
        require(changes['level'] in ('beginner', 'intermediate', 'advanced', 'recovery'), '训练水平无效')
    if 'goal_type' in changes:
        require(changes['goal_type'] is None or isinstance(changes['goal_type'], str) and changes['goal_type'] in TRAINING_GOALS, '训练目标无效')
    if 'equipment_confirmed' in changes:
        require(type(changes['equipment_confirmed']) is bool, '器械确认状态须为布尔值')
    if 'pain_notes' in changes:
        require(changes['pain_notes'] is None or isinstance(changes['pain_notes'], str) and len(changes['pain_notes']) <= 1000, '伤痛提示须为不超过 1000 字的文本或空值')
        changes['pain_notes'] = (changes['pain_notes'].strip() or None) if changes['pain_notes'] is not None else None
    for key, label, minimum, maximum in (('days_per_week', '每周训练天数', 1, 7),
                                       ('session_minutes', '单次训练时长', 10, 240),
                                       ('active_kcal_goal', '每日活动热量目标', 50, 2000)):
        if key in changes:
            require(type(changes[key]) in (int, float), f'{label}须为数字')
            value = number(changes[key], label, minimum, maximum)
            require(type(changes[key]) is not bool and value.is_integer(), f'{label}须为整数')
            changes[key] = int(value)
    for key, label in (('equipment', '器械'), ('limitations', '限制'), ('liked_exercises', '喜欢动作'), ('avoided_exercises', '排斥动作')):
        if key in changes:
            values = changes[key]
            require(isinstance(values, list) and len(values) <= 20 and
                    all(isinstance(value, str) and 1 <= len(value.strip()) <= 80 for value in values), f'{label}列表无效')
            changes[key] = list(dict.fromkeys(value.strip() for value in values))
    if 'equipment' in changes:
        require(all(value in EQUIPMENT for value in changes['equipment']), '请选择支持目录中的明确器械；未知旧值请明确改选')
    with POLICY_LOCK, transaction() as db:
        previous = _profile_state(db)
        current = previous['training']
        if current['version'] != version:
            raise ApiError('VERSION_CONFLICT', '训练偏好已变化，请读取最新设置后再编辑', 409)
        selected = current | changes
        available_exercises = set(_training_catalog(db)['exercises'])
        for key in ('liked_exercises', 'avoided_exercises'):
            if key in changes:
                require(set(changes[key]) <= available_exercises, '动作未在官方/个人目录中找到，请核对准确名称')
        require(not set(selected['liked_exercises']) & set(selected['avoided_exercises']), '同一动作不能同时喜欢和排斥')
        db.execute('''UPDATE training_profiles SET level=?,days_per_week=?,session_minutes=?,
            equipment_json=?,limitations_json=?,active_kcal_goal=?,goal_type=?,equipment_confirmed=?,pain_notes=?,
            liked_exercises_json=?,avoided_exercises_json=?,revision=revision+1,updated_at=? WHERE user_id=?''',
                   (selected['level'], selected['days_per_week'], selected['session_minutes'],
                    as_json(selected['equipment']), as_json(selected['limitations']), selected['active_kcal_goal'],
                    selected['goal_type'], selected['equipment_confirmed'], selected['pain_notes'],
                    as_json(selected['liked_exercises']), as_json(selected['avoided_exercises']), utc_now(), current_user_id()))
        provenance.record_changes(db, previous, _profile_state(db), ('training.' + key for key in changes), 'manual')
    return get_profile()


def _measurement_input(data: dict) -> tuple[str, dict]:
    version = expected_version(data)
    require(type(data.get('weight_kg')) in (int, float), '体重须为数字')
    weight = number(data.get("weight_kg"), "体重", 25, 350)
    fat = data.get("body_fat_pct")
    if fat is not None:
        require(type(fat) in (int, float), '体脂率须为数字')
        fat = number(fat, "体脂率", 0, 100)
    waist = data.get('waist_cm')
    if waist is not None:
        require(type(waist) in (int, float), '腰围须为数字')
        waist = number(waist, '腰围', 1, 300)
    stamp = valid_timestamp(data['measured_at'], '测量时间') if 'measured_at' in data else datetime.now(timezone.utc).isoformat(timespec='microseconds')
    require(measurement_time_key(stamp) <= measurement_time_key(datetime.now(timezone.utc).isoformat()), '测量时间不能在未来')
    return version, {'weight_kg': weight, 'body_fat_pct': fat, 'waist_cm': waist, 'measured_at': stamp}


def preview_measurement(data: dict) -> dict:
    version, candidate = _measurement_input(data)
    with connect() as db:
        db.execute('BEGIN')
        if version != resource_version(db, 0):
            raise ApiError('VERSION_CONFLICT', '个人数据或隐私设置已变化，请重新读取测量历史', 409)
        _manual_measurement_time_available(db, candidate['measured_at'])
        return measurement_review.preview(db, candidate, version)


def _manual_measurement_time_available(db, stamp: str) -> None:
    if db.execute('''SELECT 1 FROM body_measurements WHERE user_id=? AND source_type='manual'
            AND measured_at_key=measurement_time_key(?) LIMIT 1''', (current_user_id(), stamp)).fetchone() is not None:
        raise ApiError('MEASUREMENT_TIME_CONFLICT', '该时刻已有手工测量，请核对历史或修正实际测量时间；不会覆盖已有记录', 409)


def add_measurement(data: dict, idempotency_key: str | None = None) -> dict:
    version, candidate = _measurement_input(data)
    fingerprint = data.get('review_fingerprint')
    require(fingerprint is None or isinstance(fingerprint, str) and re.fullmatch(r'[0-9a-f]{64}', fingerprint) is not None,
            '测量复核指纹无效')
    require(fingerprint is None or 'measured_at' in data, '复核后的测量须保留预览时的测量时间')
    if idempotency_key is not None:
        require(isinstance(idempotency_key, str) and re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', idempotency_key) is not None,
                '测量请求键无效')
    digest = hashlib.sha256(as_json(candidate | {'measured_at': candidate['measured_at'] if 'measured_at' in data else None}).encode()).hexdigest()
    with POLICY_LOCK, transaction() as db:
        if version != resource_version(db, 0):
            raise ApiError('VERSION_CONFLICT', '个人数据或隐私设置已变化，请读取测量历史后再决定是否新增记录', 409)
        existing = db.execute('SELECT input_hash FROM body_measurements WHERE user_id=? AND idempotency_key=?',
                              (current_user_id(), idempotency_key)).fetchone() if idempotency_key is not None else None
        if existing:
            if existing['input_hash'] != digest:
                raise ApiError('VERSION_CONFLICT', '同一测量请求键不能用于不同内容', 409)
        else:
            _manual_measurement_time_available(db, candidate['measured_at'])
            preview = measurement_review.preview(db, candidate, version)
            if fingerprint is not None and fingerprint != preview['input_fingerprint']:
                raise ApiError('VERSION_CONFLICT', '测量比较依据已变化，请重新预览并核对后再保存', 409)
            if preview['review']['requires_review'] and fingerprint is None:
                raise ApiError('MEASUREMENT_REVIEW_REQUIRED', '测量变化触发录入复核提示，请先预览并核对时间、单位和数值后确认', 409)
            ident = new_id()
            db.execute('''INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,body_fat_pct,waist_cm,
                source_type,idempotency_key,input_hash,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)''',
                       (ident, current_user_id(), candidate['measured_at'], candidate['weight_kg'], candidate['body_fat_pct'],
                        candidate['waist_cm'], 'manual', idempotency_key, digest, utc_now()))
            provenance.record_measurement(db, ident, None, 'manual')
            _refresh_target_if_ready(db)
    return get_profile()


def list_measurements(limit=50, cursor=None) -> dict:
    require(isinstance(limit, str) or type(limit) is int, '条数须为整数')
    require(re.fullmatch(r'[0-9]{1,3}', str(limit)) is not None, '分页条数须为 1–100 的整数')
    limit = int(limit)
    require(1 <= limit <= 100, '分页条数超出范围')
    position = None
    if cursor is not None:
        require(isinstance(cursor, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,512}', cursor) is not None, '测量历史游标无效')
        try:
            position = json.loads(base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True))
        except ValueError as error:
            raise ApiError('VALIDATION_ERROR', '测量历史游标无法解码') from error
        require(isinstance(position, dict) and position.keys() == {'version', 'after'} and
                isinstance(position['after'], str) and 1 <= len(position['after']) <= 128, '测量历史游标内容无效')
        expected_version(position)
    with connect() as db:
        db.execute('BEGIN')
        revision = db.execute('SELECT revision FROM measurement_history_versions WHERE user_id=?', (current_user_id(),)).fetchone()[0]
        history_version = resource_version(db, revision)
        where, args = 'user_id=?', [current_user_id()]
        if position is not None:
            if position['version'] != history_version:
                raise ApiError('VERSION_CONFLICT', '测量历史或比较依据已变化，请重新读取历史后继续翻页；未保存输入保留', 409)
            anchor = db.execute('''SELECT rowid AS sequence,measured_at_key AS instant
                FROM body_measurements WHERE user_id=? AND id=?''', (current_user_id(), position['after'])).fetchone()
            require(anchor is not None, '测量历史游标未指向有效记录')
            if anchor['instant'] is None:
                where += ' AND measured_at_key IS NULL AND rowid<?'
                args.append(anchor['sequence'])
            else:
                where += ' AND (measured_at_key<? OR measured_at_key IS NULL OR (measured_at_key=? AND rowid<?))'
                args.extend((anchor['instant'], anchor['instant'], anchor['sequence']))
        total = db.execute('SELECT COUNT(*) FROM body_measurements WHERE user_id=?', (current_user_id(),)).fetchone()[0]
        version = resource_version(db, 0)
        rows = [dict(row) for row in db.execute(f'''SELECT id,measured_at,weight_kg,body_fat_pct,waist_cm,source_type,
            device_sample_id,created_at,source_revision,replaces_measurement_id,weight_source_version_id,fat_source_version_id,
            CASE WHEN id IN (SELECT id FROM current_body_measurements WHERE user_id=?) THEN 'current'
              WHEN id IN (SELECT id FROM body_measurement_heads WHERE user_id=?) THEN 'source_changed' ELSE 'superseded' END AS revision_status,
            (SELECT newer.id FROM body_measurements newer WHERE newer.replaces_measurement_id=body_measurements.id) AS superseded_by,
            CASE WHEN measured_at_key IS NULL THEN 'unknown' ELSE 'known' END AS time_status
            FROM body_measurements WHERE {where}
            ORDER BY measured_at_key DESC,rowid DESC LIMIT ?''', (current_user_id(), current_user_id(), *args, limit + 1))]
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = base64.urlsafe_b64encode(as_json({'version': history_version,
            'after': rows[-1]['id']}).encode()).decode().rstrip('=') if has_more else None
        records = measurement_review.records(db)
        by_id = {row['id']: row for row in records['rows']}
        for row in rows:
            row['measurement_review'] = measurement_review.evaluate(by_id[row['id']], records) if row['revision_status'] == 'current' else None
    return {'items': rows, 'total': total, 'limit': limit, 'version': version,
            'history_version': history_version, 'next_cursor': next_cursor}


def set_goal(data: dict) -> dict:
    options = _goal_options(data)
    expected = data.get('preview_fingerprint')
    require(isinstance(expected, str) and re.fullmatch(r'[0-9a-f]{64}', expected) is not None,
            '请先预览目标并提交有效的预览指纹')
    with POLICY_LOCK, transaction() as db:
        previous = _profile_state(db)
        preview = _goal_preview(previous, *options)
        if expected != preview['input_fingerprint']:
            raise ApiError('VERSION_CONFLICT', '档案、测量或当前目标已变化，请重新预览后再确认', 409)
        require(preview['can_activate'], '资料尚未完整或当前不适用自动目标，请先检查代谢与营养目标设置')
        inputs, proposed = preview['inputs'], preview['proposed_target']
        goal_type, target_weight, target_date, adjustment = options
        require(target_date is None or target_date >= inputs['effective_date'], '新目标日期不能早于档案时区的今天')
        ident = new_id()
        current_date = inputs['effective_date']
        db.execute("UPDATE goals SET status='ENDED',end_date=? WHERE user_id=? AND status='ACTIVE'", (current_date, current_user_id()))
        db.execute("""INSERT INTO goals(id,user_id,goal_type,start_date,target_weight_kg,target_date,
            calorie_adjustment,calorie_adjustment_override,status,created_at) VALUES (?,?,?,?,?,?,?,?,'ACTIVE',?)""",
            (ident, current_user_id(), goal_type, current_date, target_weight, target_date,
             inputs['calorie_adjustment_kcal'], adjustment, utc_now()))
        provenance.record_changes(db, previous, _profile_state(db), ('goal.' + key for key in provenance.GOAL_FIELDS), 'manual')
        if proposed:
            actual_inputs, _ = _goal_inputs(_profile_state(db), goal_type)
            _persist_target(db, proposed, actual_inputs, ident)
    return get_profile()


def _goal_inputs(state: dict, goal_type: str | None) -> tuple[dict, list[str]]:
    p, m = state["profile"], state["measurement"]
    settings = state['metabolism']
    missing = []
    eligibility = settings['target_eligibility']
    scope_issue = nutrition_scope_issue(state)
    if scope_issue:
        missing.append(scope_issue)
    required = []
    if settings['bmr_method'] == 'mifflin':
        required += [('formula_sex', '公式性别'), ('height_cm', '身高')]
    for field, label in required:
        if not p[field]:
            missing.append(label)
    if settings['bmr_method'] == 'mifflin' and not m:
        missing.append("体重测量")
    elif settings['bmr_method'] == 'mifflin' and m['measured_at_key'] is None:
        missing.append('测量时间未核实，请补录带时区的实际测量')
    if settings['bmr_method'] == 'manual' and settings['manual_bmr_kcal'] is None:
        missing.append('手工 BMR')
    day = today(p["timezone"])
    goal = state['goal']
    adjustment = goal['calorie_adjustment_override'] if goal else None
    inputs = {"goal_type": goal_type, "effective_date": day,
              'goal_target_weight_kg': goal['target_weight_kg'] if goal else None,
              'goal_target_date': goal['target_date'] if goal else None,
              'calorie_adjustment_kcal': adjustment if adjustment is not None
                  else float(GOAL_ADJUSTMENTS[goal_type]) if goal_type else None,
              'custom_calorie_adjustment': adjustment is not None,
              "birth_date": p["birth_date"], "formula_sex": p["formula_sex"], 'timezone': p['timezone'],
              "height_cm": p["height_cm"], "activity_level": p["activity_level"],
              'occupation_activity': p['occupation_activity'], 'average_steps_per_day': p['average_steps_per_day'],
              'activity_profile_source': p['activity_profile_source'],
              'activity_profile_updated_at': p['activity_profile_updated_at'],
              'activity_profile_version': p['activity_profile_version'],
              "profile_version": p["profile_version"], "profile_edit_version": p["version"],
              "measurement_id": m["id"] if m else None,
              "measurement_source": m["source_type"] if m else None,
              "measured_at": m["measured_at"] if m else None,
              "weight_kg": m["weight_kg"] if m else None,
              'bmr_method': settings['bmr_method'], 'manual_bmr_kcal': settings['manual_bmr_kcal'],
              'activity_factor': settings['activity_factor_override'] if settings['activity_factor_override'] is not None
                  else float(ACTIVITY_FACTORS[p['activity_level']]),
              'custom_activity_factor': settings['activity_factor_override'] is not None,
              'locked_fields': settings['locked_fields'], 'target_eligibility': eligibility,
              'target_scope_confirmed': scope_issue is None,
              'tdee_method': settings['tdee_method'],
              'calibration_id': state['calibration']['id'] if state['calibration'] else None,
              'calibrated_tdee_kcal': state['calibration']['tdee_kcal'] if state['calibration'] else None,
              'calibration_period_start': state['calibration']['period_start'] if state['calibration'] else None,
              'calibration_period_end': state['calibration']['period_end'] if state['calibration'] else None,
              'calibration_method_version': state['calibration']['method_version'] if state['calibration'] else None,
              'calibration_source_fingerprint': state['calibration']['source_fingerprint'] if state['calibration'] else None}
    if p['birth_date']:
        inputs["age"] = _age(p["birth_date"], date.fromisoformat(day))
    inputs['field_provenance'] = provenance.input_snapshot(state, inputs)
    return inputs, missing


def _calculate_target(inputs: dict) -> dict:
    manual = inputs['bmr_method'] == 'manual'
    bmr = Decimal(str(inputs['manual_bmr_kcal'])) if manual else mifflin_bmr(
        inputs['age'], inputs['height_cm'], inputs['weight_kg'], inputs['formula_sex'])
    algorithm = 'manual-bmr-v1' if manual else 'mifflin-v1'
    if inputs['custom_activity_factor'] and inputs['tdee_method'] == 'activity':
        algorithm += '+custom-factor-v1'
    if inputs['tdee_method'] == 'trend':
        algorithm += '+' + inputs['calibration_method_version']
    if inputs['custom_calorie_adjustment']:
        algorithm += '+goal-adjustment-v1'
    return vars(allocate_targets(bmr, Decimal(str(inputs['activity_factor'])), inputs['goal_type'],
                                 inputs['locked_fields'], algorithm, bmr_is_manual=manual,
                                 tdee_override=Decimal(str(inputs['calibrated_tdee_kcal'])) if inputs['tdee_method'] == 'trend' else None,
                                 adjustment_override=Decimal(str(inputs['calorie_adjustment_kcal']))
                                     if inputs['custom_calorie_adjustment'] else None))


def _goal_options(data: dict) -> tuple[str, float | None, str | None, float | None]:
    require(data.keys() <= {'goal_type', 'target_weight_kg', 'target_date',
                           'calorie_adjustment_override', 'preview_fingerprint'}, '目标请求字段无效')
    goal_type = data.get('goal_type')
    require(isinstance(goal_type, str) and goal_type in GOAL_ADJUSTMENTS, '目标类型无效')
    target_weight = data.get('target_weight_kg')
    if target_weight is not None:
        require(type(target_weight) in (int, float), '目标体重须为数字')
        target_weight = number(target_weight, '目标体重', 25, 350)
    target_date = data.get('target_date')
    if target_date is not None:
        target_date = valid_date(target_date)
    adjustment = data.get('calorie_adjustment_override')
    if adjustment is not None:
        require(type(adjustment) in (int, float), '热量调整须为数字')
        adjustment = number(adjustment, '热量调整', -1_000_000, 1_000_000)
    return goal_type, target_weight, target_date, adjustment


def preview_goal(data: dict) -> dict:
    options = _goal_options(data)
    with connect() as db:
        db.execute('BEGIN')
        state = _profile_state(db)
        proposal = _goal_preview(state, *options)
        require(options[2] is None or options[2] >= proposal['inputs']['effective_date'],
                '新目标日期不能早于档案时区的今天')
        return proposal


def _goal_preview(state: dict, goal_type: str, target_weight: float | None, target_date: str | None,
                  adjustment: float | None) -> dict:
    candidate = state | {'goal': {'goal_type': goal_type, 'target_weight_kg': target_weight,
                                   'target_date': target_date, 'calorie_adjustment_override': adjustment},
                         '_pending_fields': {'goal.' + key for key in provenance.GOAL_FIELDS} | {'goal_rule.adjustment_kcal'}}
    inputs, missing = _goal_inputs(candidate, goal_type)
    fingerprint_inputs = {"inputs": inputs,
                          "current_goal_id": state["goal"]["id"] if state["goal"] else None,
                          "current_target_id": state["target"]["id"] if state["target"] else None,
                          "target_weight_kg": target_weight}
    fingerprint = hashlib.sha256(json.dumps(fingerprint_inputs, ensure_ascii=False, sort_keys=True,
                                            separators=(",", ":")).encode("utf-8")).hexdigest()
    proposed = None
    if not missing:
        proposed = _calculate_target(inputs)
    warnings = []
    lower, upper = {'fat_loss': (-500, -300), 'muscle_gain': (200, 300),
                    'maintenance': (0, 0), 'recovery': (0, 0)}[goal_type]
    if adjustment is not None and not lower <= adjustment <= upper:
        warnings.append('自定义热量调整超出当前阶段的默认建议范围，请复核；本应用未作个体医学安全评估')
    if proposed and proposed['allocation_basis'] != 'automatic':
        warnings.append('手工热量或宏量锁定影响最终摄入目标；所填调整不一定等于实际预算变化')
    if proposed and proposed['automatic_floor_applied'] and proposed['allocation_basis'] == 'automatic':
        warnings.append('未锁定摄入目标采用既有产品下限 1200 kcal，不代表个体医学安全评估')
    current = state["target"]
    return {"goal_type": goal_type, "target_weight_kg": target_weight, 'target_date': target_date,
            'calorie_adjustment_override': adjustment, 'warnings': warnings,
            "ready": not missing, "missing_fields": missing,
            "can_activate": inputs['target_scope_confirmed'] and (not missing or current is None),
            "effective_from": inputs["effective_date"], "inputs": inputs,
            "current_target": current, "proposed_target": proposed,
            "delta_kcal": round(proposed["target_kcal"] - current["kcal"], 1)
            if proposed and current else None,
            "input_fingerprint": fingerprint}


def preferences_catalog() -> dict:
    with connect() as db:
        foods = {row['id']: row['name'] for row in db.execute('SELECT id,name FROM food_items ORDER BY id')}
    return {'allergens': ALLERGENS, 'severities': SEVERITIES,
            'restrictions': RESTRICTIONS, 'foods': foods, 'flavors': list(FLAVORS),
            'preference_categories': {
                'like_food': {'label': '喜欢食材', 'values': foods},
                'dislike_food': {'label': '不喜欢食材（软偏好）', 'values': foods},
                'cuisine': {'label': '菜系', 'values': CUISINES},
                'spice': {'label': '辣度', 'values': SPICE_LEVELS},
                'scenario': {'label': '场景优先级', 'values': SCENARIOS}}}


def _preference_values(db, data: dict) -> tuple[dict, list[dict]]:
    version = expected_version(data)
    require(data.keys() <= {'version', 'allergies', 'allergy_severities', 'restrictions', 'preferences', 'dining'},
            '饮食偏好请求字段无效')
    require(all(key in data for key in ('allergies', 'restrictions', 'preferences')),
            '请完整提交过敏原、忌口和偏好列表')
    allergies, restrictions, preferences = data['allergies'], data['restrictions'], data['preferences']
    require(isinstance(allergies, list) and len(allergies) <= 50 and
            all(isinstance(item, str) and 0 < len(item.strip()) <= 80 for item in allergies), '过敏原列表无效')
    require(isinstance(restrictions, list) and len(restrictions) <= 50 and
            all(isinstance(item, str) and 0 < len(item.strip()) <= 80 for item in restrictions), '忌口列表无效')
    require(isinstance(preferences, list) and len(preferences) <= 100, '偏好列表无效')
    dining = data.get("dining")
    if dining is not None:
        require(isinstance(dining, dict), "用餐偏好无效")
        require(dining.keys() <= {'max_cost_cny', 'max_cook_minutes', 'flavors', 'flavor_weights', 'preferred_scenario'}, '用餐偏好字段无效')
        cost = dining.get("max_cost_cny")
        minutes = dining.get("max_cook_minutes")
        require(type(cost) is not bool, '单餐预算须为数字')
        cost = number(cost, "单餐预算", 1, 1000) if cost is not None else None
        if minutes is not None:
            parsed_minutes = number(minutes, "最长烹饪时间", 5, 240)
            require(type(minutes) is not bool and parsed_minutes.is_integer(), "最长烹饪时间须为整数分钟")
            minutes = int(parsed_minutes)
        flavors = dining.get("flavors", [])
        require(isinstance(flavors, list) and len(flavors) <= 8 and
                all(isinstance(x, str) and x in FLAVORS for x in flavors),
                "口味偏好无效")
        flavor_weights = dining.get('flavor_weights', {})
        require(isinstance(flavor_weights, dict) and flavor_weights.keys() == set(flavors) and
                all(type(value) in (int, float) and -1 <= value <= 1 for value in flavor_weights.values()), '请为每项口味提交 -1 至 1 的优先权重')
        scenario = dining.get("preferred_scenario", "self_cook")
        require(scenario in (*SCENARIOS, 'any'), "偏好场景无效")
    current_grades = {row['allergen_code']: row['severity'] for row in db.execute(
        'SELECT allergen_code,severity FROM user_allergies WHERE user_id=? AND active=1', (current_user_id(),))}
    grades = data.get('allergy_severities')
    require('allergy_severities' not in data or isinstance(grades, dict) and all(
        key in ALLERGENS and isinstance(value, str) and value in SEVERITIES for key, value in grades.items()),
        '严重程度须使用标准过敏原代码及允许的自报等级')
    allergy_rows, restriction_rows, preference_rows, mappings = [], [], [], []
    seen_allergies = set()
    for item in allergies:
        raw_code = item.strip().lower()
        code = ALLERGEN_ALIASES.get(raw_code)
        require(code is not None,
                f"暂不支持过敏原「{raw_code[:30]}」，请不要依赖推荐判断该食物是否安全")
        mappings.append({'kind': 'allergy', 'raw': item, 'code': code, 'label': ALLERGENS[code]})
        if code in seen_allergies:
            continue
        seen_allergies.add(code)
        allergy_rows.append(code)
    require(grades is None or grades.keys() == seen_allergies, '请为每项过敏原提交严重程度，移除项不能残留等级')
    severities = {code: grades[code] if grades is not None else current_grades.get(code, 'unknown') for code in sorted(seen_allergies)}
    foods = {row['id']: row['name'] for row in db.execute('SELECT id,name FROM food_items')}
    food_aliases = {}
    for key, value in foods.items():
        food_aliases.setdefault(value.lower(), set()).add(key)
    for row in db.execute('SELECT alias,food_id FROM food_aliases'):
        food_aliases.setdefault(row['alias'].lower(), set()).add(row['food_id'])
    restriction_aliases = {key.lower(): key for key in foods} | ALLERGEN_ALIASES | RESTRICTION_ALIASES
    seen_restrictions = set()
    for item in restrictions:
        raw = item.strip().lower()
        code = restriction_aliases.get(raw)
        if code is None and raw in food_aliases:
            matches = food_aliases[raw]
            require(len(matches) == 1, f'忌口「{item[:30]}」对应多个食材，请使用支持目录中的明确食材代码')
            code = next(iter(matches))
        require(code is not None, f'无法把忌口「{item[:30]}」映射到支持的标签，请选择明确食材或已支持的饮食模式')
        mappings.append({'kind': 'restriction', 'raw': item, 'code': code,
                         'label': RESTRICTIONS.get(code) or ALLERGENS.get(code) or foods[code]})
        if code in seen_restrictions:
            continue
        seen_restrictions.add(code)
        restriction_rows.append(code)
    seen_preferences = set()
    supported_preferences = {'like_food': foods, 'dislike_food': foods, 'cuisine': CUISINES,
                             'spice': SPICE_LEVELS, 'scenario': SCENARIOS}
    for item in preferences:
        require(isinstance(item, dict), "偏好项无效")
        category = item.get("category")
        value = item.get("value_code")
        require(isinstance(category, str) and isinstance(value, str), "偏好项须为文本")
        category, value = category.strip(), value.strip()
        require(category and value and len(category) <= 40 and len(value) <= 80, "偏好项无效")
        require(category in supported_preferences and value in supported_preferences[category], '请选择支持的偏好类别和标准标签')
        require(type(item.get('weight', 1)) in (int, float), '偏好权重须为数字')
        weight = number(item.get("weight", 1), "偏好权重", -1, 1)
        require(category not in ('like_food', 'dislike_food') or weight >= 0, '喜欢/不喜欢食材使用 0 至 1 的强度；方向由类别指定')
        require((category, value) not in seen_preferences, '同一偏好标签只能保留一条权重，请明确调整或移除重复项')
        seen_preferences.add((category, value))
        preference_rows.append({'category': category, 'value_code': value, 'weight': weight})
    values = {'version': version, 'allergies': sorted(allergy_rows), 'allergy_severities': severities,
              'restrictions': sorted(restriction_rows), 'preferences': preference_rows}
    if dining is not None:
        values['dining'] = {'max_cost_cny': cost, 'max_cook_minutes': minutes,
                            'flavors': list(dict.fromkeys(flavors)), 'flavor_weights': flavor_weights, 'preferred_scenario': scenario}
    return values, mappings


def _preferences_preview(db, data: dict) -> dict:
    values, mappings = _preference_values(db, data)
    revision = db.execute('SELECT preferences_revision FROM profiles WHERE user_id=?', (current_user_id(),)).fetchone()[0]
    if resource_version(db, revision) != values['version']:
        raise ApiError('VERSION_CONFLICT', '饮食偏好或过敏限制已变化，请读取最新设置后再编辑', 409)
    warnings = ['严重程度为用户自报；所有等级（包括未分级）均作为硬约束排除，不代表餐厅配料或交叉接触已核实。']
    if set(values['restrictions']) & {'halal', 'kosher', 'gluten_free'}:
        warnings.append('当前目录没有清真/洁食认证或无麸质批次及制作链证据，无法给出满足所选要求的推荐。')
    return {'values': values, 'mappings': mappings, 'warnings': warnings,
            'input_fingerprint': hashlib.sha256(json.dumps({'request': data, 'values': values, 'mappings': mappings},
                ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}


def preview_preferences(data: dict) -> dict:
    with connect() as db:
        db.execute('BEGIN')
        return _preferences_preview(db, data)


def set_preferences(data: dict) -> dict:
    fingerprint = data.get('preview_fingerprint')
    require(isinstance(fingerprint, str) and re.fullmatch(r'[0-9a-f]{64}', fingerprint) is not None,
            '请先预览并确认过敏原和标准忌口标签')
    request = {key: value for key, value in data.items() if key != 'preview_fingerprint'}
    with POLICY_LOCK, transaction() as db:
        proposal = _preferences_preview(db, request)
        if proposal['input_fingerprint'] != fingerprint:
            raise ApiError('VERSION_CONFLICT', '限制、分级或映射已变化，请重新预览并确认', 409)
        values = proposal['values']
        previous = _profile_state(db)
        notes = {row['allergen_code']: row['notes'] for row in db.execute('SELECT allergen_code,notes FROM user_allergies WHERE user_id=?', (current_user_id(),))}
        db.execute('DELETE FROM user_allergies WHERE user_id=?', (current_user_id(),))
        db.execute('DELETE FROM user_dietary_restrictions WHERE user_id=?', (current_user_id(),))
        db.execute('DELETE FROM user_preferences WHERE user_id=?', (current_user_id(),))
        db.executemany('INSERT INTO user_allergies(id,user_id,allergen_code,severity,notes) VALUES (?,?,?,?,?)',
            [(new_id(), current_user_id(), code, values['allergy_severities'][code], notes.get(code)) for code in values['allergies']])
        db.executemany('INSERT INTO user_dietary_restrictions(id,user_id,restriction_code,kind) VALUES (?,?,?,?)',
            [(new_id(), current_user_id(), code, 'pattern' if code in RESTRICTIONS else 'avoid') for code in values['restrictions']])
        db.executemany('INSERT INTO user_preferences(id,user_id,category,value_code,weight) VALUES (?,?,?,?,?)',
            [(new_id(), current_user_id(), row['category'], row['value_code'], row['weight']) for row in values['preferences']])
        dining = values.get('dining')
        if dining is not None:
            db.execute("""INSERT INTO dining_preferences(user_id,max_cost_cny,max_cook_minutes,
                flavor_codes_json,flavor_weights_json,preferred_scenario) VALUES (?,?,?,?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET max_cost_cny=excluded.max_cost_cny,
                max_cook_minutes=excluded.max_cook_minutes,flavor_codes_json=excluded.flavor_codes_json,
                flavor_weights_json=excluded.flavor_weights_json,
                preferred_scenario=excluded.preferred_scenario,updated_at=CURRENT_TIMESTAMP""",
                (current_user_id(), dining['max_cost_cny'], dining['max_cook_minutes'], as_json(dining['flavors']),
                 as_json(dining['flavor_weights']), dining['preferred_scenario']))
        db.execute('UPDATE profiles SET preferences_revision=preferences_revision+1,preferences_updated_at=? WHERE user_id=?',
                   (utc_now(), current_user_id()))
        keys = {'diet.allergies', 'diet.allergy_severities', 'diet.restrictions', 'diet.preferences'}
        if dining is not None:
            keys.update('dining.' + key for key in provenance.DINING_FIELDS)
        provenance.record_changes(db, previous, _profile_state(db), keys, 'manual')
    return get_profile()


def check_dietary_constraints(state: dict) -> None:
    if state['dietary_review_issues']:
        raise ApiError('DIETARY_REVIEW_REQUIRED', '原有限制尚未映射到支持的标准标签，请在个人页重新预览并确认：' +
                       '、'.join(state['dietary_review_issues']), 409)


def check_profile_context(db, state: dict) -> None:
    current = _profile_state(db)
    def versions(value):
        return (value['profile']['version'], value['preferences_version'],
                value['provenance_version'],
                value['goal']['id'] if value['goal'] else None,
                value['target']['id'] if value['target'] else None)
    if versions(current) != versions(state):
        raise ApiError('VERSION_CONFLICT', '基础资料、目标或饮食限制已变化，请重新生成建议', 409)


def nutrition_scope_issue(state: dict) -> str | None:
    eligibility = state['metabolism']['target_eligibility']
    if eligibility == 'unknown':
        return '自动目标适用范围尚未确认'
    if eligibility == 'pregnancy_lactation':
        return '孕哺期不提供自动目标'
    if eligibility == 'special_condition':
        return '特殊疾病或需专业指导的情况不提供自动目标'
    profile = state['profile']
    if not profile['birth_date']:
        return '出生日期'
    if not 18 <= _age(profile['birth_date'], date.fromisoformat(today(profile['timezone']))) <= 120:
        return '18–120 岁的适用年龄'
    if state['metabolism']['tdee_method'] == 'trend' and state['calibration'] is None:
        return '原校准数据已清除，请重新校准或明确恢复活动系数估算'
    return None


def check_nutrition_eligibility(state: dict) -> None:
    issue = nutrition_scope_issue(state)
    if issue:
        raise ApiError('TARGET_NOT_APPLICABLE', issue + '；自动营养目标及饮食方案暂不可用，请在个人页检查适用范围或寻求专业指导', 409)


def _persist_target(db, target, inputs: dict, goal_id: str) -> None:
    inputs = inputs | {'allocation_basis': target['allocation_basis'],
                       'automatic_floor_applied': target['automatic_floor_applied']}
    day = inputs["effective_date"]
    previous_day = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    db.execute('''UPDATE nutrition_targets SET effective_to=? WHERE user_id=? AND effective_from<=?
        AND (effective_to IS NULL OR effective_to>=?)''', (previous_day, current_user_id(), day, day))
    ident = new_id()
    db.execute("""INSERT INTO nutrition_targets(id,user_id,effective_from,kcal,bmr_kcal,tdee_kcal,
        carb_g,protein_g,fat_g,algorithm_version,input_snapshot_json,goal_id,
        measurement_id,profile_version,fiber_g,water_ml,locked_fields_json,calibration_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ident, current_user_id(), day, target['target_kcal'], target['bmr_kcal'], target['tdee_kcal'],
         target['carb_g'], target['protein_g'], target['fat_g'], target['algorithm_version'],
         as_json(inputs), goal_id, inputs["measurement_id"], inputs["profile_version"],
         target['fiber_g'], target['water_ml'], as_json(target['locked_fields']), inputs['calibration_id']))
    provenance.record_changes(db, None, _profile_state(db), ('target.' + key for key in provenance.TARGET_FIELDS), 'calculated')


def _refresh_target_if_ready(db) -> None:
    state = _profile_state(db)
    g = state["goal"]
    if not g:
        return
    inputs, missing = _goal_inputs(state, g["goal_type"])
    if missing:
        return
    if state['target'] and all(state['target']['inputs'].get(key) == value for key, value in inputs.items()):
        return
    _persist_target(db, _calculate_target(inputs), inputs, g['id'])
