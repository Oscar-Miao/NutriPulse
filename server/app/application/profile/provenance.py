"""Field-level provenance, explicit user reviews and immutable calculation evidence."""
import hashlib
import json
import re

from app.domain.metabolism import GOAL_ADJUSTMENTS
from app.infrastructure.agent.sharing import POLICY_LOCK
from app.infrastructure.db.database import connect, transaction
from app.shared.errors import ApiError, require
from app.shared.measurement_time import measurement_time_key
from app.shared.resource_version import expected_version, resource_version
from app.shared.util import current_user_id, as_json, new_id, utc_now


PROFILE_FIELDS = {
    'display_name': ('昵称', None), 'timezone': ('档案时区', None),
    'birth_date': ('出生日期', None), 'formula_sex': ('公式性别', None),
    'height_cm': ('身高', 'cm'), 'activity_level': ('日常活动等级', None),
    'occupation_activity': ('职业活动', None), 'average_steps_per_day': ('日常平均步数', '步/日'),
}
METABOLISM_FIELDS = {
    'bmr_method': ('BMR 模式', None), 'manual_bmr_kcal': ('手工 BMR', 'kcal/日'),
    'activity_factor_override': ('自定义活动系数', None),
    'target_eligibility': ('自动目标适用范围', None), 'tdee_method': ('TDEE 来源选择', None),
}
LOCK_FIELDS = {'kcal': ('锁定摄入热量', 'kcal/日'), 'carb_g': ('锁定碳水', 'g/日'),
               'protein_g': ('锁定蛋白质', 'g/日'), 'fat_g': ('锁定脂肪', 'g/日'),
               'fiber_g': ('锁定纤维', 'g/日'), 'water_ml': ('锁定饮水', 'ml/日')}
MEASUREMENT_FIELDS = {'weight_kg': ('当前体重', 'kg'), 'body_fat_pct': ('当前体脂率', '%'),
                      'waist_cm': ('当前腰围', 'cm'), 'measured_at': ('当前测量时刻', None)}
GOAL_FIELDS = {'goal_type': ('阶段类型', None), 'target_weight_kg': ('目标体重', 'kg'),
               'target_date': ('目标日期', None), 'calorie_adjustment_override': ('手工热量调整', 'kcal/日')}
TRAINING_FIELDS = {'level': ('训练水平', None), 'days_per_week': ('每周训练天数', '天'),
                   'session_minutes': ('单次训练时长', '分钟'), 'active_kcal_goal': ('活动热量目标', 'kcal/日'),
                   'equipment': ('可用器械', None), 'limitations': ('训练限制', None),
                   'goal_type': ('独立训练目标', None), 'equipment_confirmed': ('器械可用性已确认', None),
                   'pain_notes': ('自填伤痛提示', None), 'liked_exercises': ('喜欢动作', None),
                   'avoided_exercises': ('排斥动作', None)}
DINING_FIELDS = {'max_cost_cny': ('单餐预算', '元'), 'max_cook_minutes': ('烹饪时长上限', '分钟'),
                 'flavors': ('口味偏好', None), 'flavor_weights': ('口味优先权重', None), 'preferred_scenario': ('用餐场景', None)}
TARGET_FIELDS = {'bmr_kcal': ('目标采用的 BMR', 'kcal/日'), 'tdee_kcal': ('目标采用的 TDEE', 'kcal/日'),
                 'kcal': ('每日摄入目标', 'kcal'), 'carb_g': ('碳水目标', 'g'),
                 'protein_g': ('蛋白质目标', 'g'), 'fat_g': ('脂肪目标', 'g'),
                 'fiber_g': ('纤维目标', 'g'), 'water_ml': ('饮水目标', 'ml')}
CALIBRATION_FIELDS = {'tdee_kcal': ('观测校准消耗', 'kcal/日'), 'period_start': ('校准开始日期', None),
                      'period_end': ('校准结束日期', None), 'method_version': ('校准方法版本', None)}
CONNECTION_FIELDS = {'provider': ('设备平台', None), 'status': ('设备连接状态', None),
                      'scopes': ('设备授权范围', None), 'sync_cursor': ('同步游标', None),
                      'last_synced_at': ('最近同步时间', None)}
PRIVACY_FIELDS = {'agent_sharing_enabled': ('联网 AI 共享', None),
                  'chat_retention_days': ('对话保留天数', '天'), 'photo_retention_days': ('照片草稿保留天数', '天')}
REFERENCES = ('measurement_id', 'goal_id', 'target_id', 'calibration_id', 'connection_id', 'sample_id')
INITIAL_KEYS = ('__user_initial', '__profile_initial', '__training_initial', '__privacy_initial')


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _measurement_time(value) -> tuple[str | None, str | None]:
    if measurement_time_key(value) is None:
        return None, '原测量时间缺少时区、格式无效或精度无法核实，生效时刻未知'
    return value, None


def describe(db, state: dict) -> dict:
    """Describe the actual owner/value of each currently implemented profile field."""
    fields = {}
    def add(group, prefix, values, definitions, owner, *, reference=None, source='legacy_unknown',
            source_ref=None, effective_at=None, updated_at=None, intrinsic=False, can_review=True, time_issue=None):
        for name, (label, unit) in definitions.items():
            key = prefix + '.' + name
            fields[key] = {'field': key, 'group': group, 'label': label, 'unit': unit,
                'owner_id': owner, 'value': values.get(name) if values else None,
                'source': source, 'source_ref': source_ref, 'effective_at': effective_at,
                'updated_at': updated_at, 'intrinsic': intrinsic, 'can_review': can_review,
                'time_issue': time_issue, **{ref: None for ref in REFERENCES}}
            if reference and owner:
                fields[key][reference] = owner
    p, m, g, t, c = (state[key] for key in ('profile', 'measurement', 'goal', 'target', 'calibration'))
    add('基础档案', 'profile', p, PROFILE_FIELDS, current_user_id())
    avatar = state['avatar']
    add('基础身份', 'avatar', avatar, {'image_sha256': ('当前头像指纹', None)}, current_user_id(),
        source='manual', source_ref='avatar-upload-v1', can_review=False,
        effective_at=avatar['updated_at'], updated_at=avatar['updated_at'])
    add('代谢设置', 'metabolism', state['metabolism'], METABOLISM_FIELDS, current_user_id())
    add('营养锁定', 'lock', state['metabolism']['locked_fields'], LOCK_FIELDS, current_user_id())
    measured_at, issue = _measurement_time(m['measured_at']) if m else (None, None)
    add('身体测量', 'measurement', m, MEASUREMENT_FIELDS, m['id'] if m else None,
        reference='measurement_id', source='manual' if m and m['source_type'] == 'manual' else 'device',
        source_ref=m['source_type'] if m else None, effective_at=measured_at,
        updated_at=m['created_at'] if m else None, intrinsic=True, time_issue=issue)
    if m and m['source_type'] != 'manual':
        fields['measurement.body_fat_pct']['effective_at'] = None
        fields['measurement.body_fat_pct']['time_issue'] = '设备体脂的独立测量时刻未记录'
    add('阶段目标', 'goal', g, GOAL_FIELDS, g['id'] if g else None, reference='goal_id',
        effective_at=g['start_date'] if g else None)
    adjustment = (g['calorie_adjustment_override'] if g['calorie_adjustment_override'] is not None
                  else float(GOAL_ADJUSTMENTS[g['goal_type']])) if g else None
    add('阶段目标', 'goal_rule', {'adjustment_kcal': adjustment}, {'adjustment_kcal': ('阶段实际热量调整', 'kcal/日')},
        g['id'] if g else None, reference='goal_id', source='manual' if g and g['calorie_adjustment_override'] is not None else 'calculated',
        source_ref='goal-default-or-override-v1',
        intrinsic=True, can_review=False)
    add('训练偏好', 'training', state['training'], TRAINING_FIELDS, current_user_id())
    add('饮食限制与偏好', 'diet', {key: state[key] for key in ('allergies', 'allergy_severities', 'restrictions', 'preferences')},
        {'allergies': ('过敏原列表', None), 'allergy_severities': ('过敏原自报严重程度', None),
         'restrictions': ('忌口列表', None), 'preferences': ('饮食偏好权重', None)}, current_user_id())
    add('饮食限制与偏好', 'dining', state['dining'], DINING_FIELDS, current_user_id())
    add('当前目标快照', 'target', t, TARGET_FIELDS, t['id'] if t else None, reference='target_id',
        source='calculated', source_ref=t['algorithm_version'] if t else None,
        effective_at=t['effective_from'] if t else None, updated_at=t['created_at'] if t else None,
        intrinsic=True, can_review=False)
    add('观测校准', 'calibration', c, CALIBRATION_FIELDS, c['id'] if c else None, reference='calibration_id',
        source='calculated', source_ref=c['method_version'] if c else None,
        effective_at=c['period_end'] if c else None, updated_at=c['created_at'] if c else None,
        intrinsic=True, can_review=False)
    if t:
        for key in t['locked_fields']:
            fields['target.' + key]['source'] = 'manual'
            fields['target.' + key]['source_ref'] = 'locked-field-snapshot'
    for row in db.execute('''SELECT id,provider,status,scopes_json,sync_cursor,last_synced_at
        FROM device_connections WHERE user_id=? ORDER BY rowid''', (current_user_id(),)):
        connection = dict(row)
        connection['scopes'] = json.loads(connection.pop('scopes_json'))
        add('设备', 'device.' + connection['id'], connection, CONNECTION_FIELDS, connection['id'],
            reference='connection_id', source='runtime', source_ref=connection['provider'], can_review=False)
    privacy = dict(db.execute('''SELECT agent_sharing_enabled,chat_retention_days,photo_retention_days
        FROM privacy_settings WHERE user_id=?''', (current_user_id(),)).fetchone())
    privacy['agent_sharing_enabled'] = bool(privacy['agent_sharing_enabled'])
    add('隐私', 'privacy', privacy, PRIVACY_FIELDS, current_user_id(), can_review=False)
    return fields


def _metadata(desc: dict, event=None) -> dict:
    value = desc['value']
    if event is not None and json.loads(event['value_json']) == value:
        meta = {key: event[key] for key in ('source', 'source_ref', 'effective_at', 'updated_at',
                                           'verification', 'reviewed_at', 'time_issue')}
        identity = event['id']
    else:
        source = desc['source'] if desc['intrinsic'] else 'legacy_unknown'
        meta = {key: desc[key] for key in ('source_ref', 'effective_at', 'updated_at', 'time_issue')}
        meta.update({'source': source, 'verification': 'calculated_unvalidated' if source == 'calculated' else 'unverified',
                     'reviewed_at': None})
        if not desc['intrinsic']:
            meta.update({'source_ref': None, 'effective_at': None, 'updated_at': None})
        if event is not None:
            # An untracked owner update cannot inherit an old review or timestamp.
            meta.update({'source': 'legacy_unknown', 'updated_at': None, 'reviewed_at': None,
                         'verification': 'unverified'})
        identity = ['record', meta]
    if value is None:
        meta['verification'] = 'not_set'
        if desc['owner_id'] is None:
            meta.update({'source': 'not_recorded', 'source_ref': None, 'effective_at': None, 'updated_at': None})
    meta['version'] = _hash([desc['field'], desc['owner_id'], value, identity])
    return meta


def attach(db, state: dict) -> dict:
    descriptions = describe(db, state)
    owners = sorted({desc['owner_id'] for desc in descriptions.values() if desc['owner_id']})
    placeholders = ','.join('?' for _ in owners)
    latest = {(row['field_key'], row['owner_id']): row for row in db.execute(f'''
        SELECT e.* FROM profile_field_events e WHERE e.rowid IN (
          SELECT MAX(rowid) FROM profile_field_events WHERE user_id=? AND owner_id IN ({placeholders})
          GROUP BY field_key,owner_id)''', (current_user_id(), *owners))}
    initialized = {}
    for (key, owner), row in latest.items():
        if key in INITIAL_KEYS:
            for field, value in json.loads(row['value_json']).items():
                initialized[(field, owner)] = dict(row) | {'field_key': field, 'value_json': as_json(value)}
    records = {key: latest.get((key, desc['owner_id']), initialized.get((key, desc['owner_id'])))
               for key, desc in descriptions.items()}
    metadata = {key: _metadata(desc, records[key]) for key, desc in descriptions.items()}
    for key, desc in descriptions.items():
        event = records[key]
        if event is not None and json.loads(event['value_json']) == desc['value']:
            desc['sample_id'] = event['sample_id']
            if desc['intrinsic']:
                for name in ('effective_at', 'source_ref', 'time_issue'):
                    desc[name] = event[name]
    state['_field_descriptions'], state['_field_provenance'] = descriptions, metadata
    state['_field_records'] = records
    # Sync progress does not invalidate a model reply that uses only profile data.
    state['provenance_version'] = _hash({key: value['version'] for key, value in metadata.items()
        if not key.startswith(('device.', 'privacy.', 'avatar.'))})
    return state


def _append(db, desc: dict, meta: dict, event_type: str) -> None:
    db.execute('''INSERT INTO profile_field_events(id,user_id,field_key,owner_id,group_name,label,unit,value_json,
        source,source_ref,effective_at,updated_at,verification,reviewed_at,time_issue,event_type,recorded_at,
        measurement_id,goal_id,target_id,calibration_id,connection_id,sample_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        (new_id(), current_user_id(), desc['field'], desc['owner_id'], desc['group'], desc['label'], desc['unit'], as_json(desc['value']),
         *(meta[key] for key in ('source', 'source_ref', 'effective_at', 'updated_at', 'verification', 'reviewed_at', 'time_issue')),
         event_type, utc_now(), *(desc[ref] for ref in REFERENCES)))


def record_changes(db, before: dict | None, after: dict, keys, source: str) -> bool:
    previous = before['_field_descriptions'] if before is not None else {}
    changed = False
    for key in keys:
        desc = after['_field_descriptions'][key]
        if desc['owner_id'] is None:
            continue
        old = previous.get(key)
        if old and old['owner_id'] == desc['owner_id'] and old['value'] == desc['value'] and (
                not desc['intrinsic'] or all(old[name] == desc[name] for name in ('effective_at', 'source_ref', 'sample_id'))):
            continue
        if old and old['owner_id'] == desc['owner_id']:
            existing = before['_field_records'][key]
            if existing is None and old['value'] is not None:
                _append(db, old, before['_field_provenance'][key], 'legacy_baseline')
        stamp = utc_now()
        actual_source = desc['source'] if desc['intrinsic'] else source
        meta = {'source': actual_source, 'source_ref': desc['source_ref'],
                'effective_at': desc['effective_at'] if desc['intrinsic'] or desc['goal_id'] else stamp,
                'updated_at': stamp, 'verification': 'calculated_unvalidated' if actual_source == 'calculated' else 'unverified',
                'reviewed_at': None, 'time_issue': desc['time_issue']}
        if desc['value'] is None:
            meta['verification'] = 'not_set'
        _append(db, desc, meta, 'reset_state' if source == 'system_reset' else 'value_changed')
        changed = True
    return changed


def record_measurement(db, ident: str, previous: dict | None, source: str, samples: dict | None = None) -> bool:
    from app.application.profile.service import _profile_state
    state = _profile_state(db)
    row = dict(db.execute('SELECT * FROM body_measurements WHERE id=? AND user_id=?', (ident, current_user_id())).fetchone())
    after = attach(db, state | {'measurement': row})
    before = attach(db, state | {'measurement': previous}) if previous is not None else None
    if samples is not None:
        for key, sample in samples.items():
            desc = after['_field_descriptions']['measurement.' + key]
            moment, issue = _measurement_time(sample['start_at']) if sample else (None, '未找到对应的设备测量')
            desc.update({'effective_at': moment, 'time_issue': issue, 'sample_id': sample['id'] if sample else None,
                         'source_ref': row['source_type']})
            if sample and sample.get('source_metadata_json'):
                app_id = json.loads(sample['source_metadata_json'])['app_id']
                if app_id is not None:
                    desc['source_ref'] += ':' + app_id
    return record_changes(db, before, after, ('measurement.' + key for key in MEASUREMENT_FIELDS), source)


INPUT_FIELDS = {
    'timezone': 'profile.timezone',
    'birth_date': 'profile.birth_date', 'formula_sex': 'profile.formula_sex', 'height_cm': 'profile.height_cm',
    'activity_level': 'profile.activity_level', 'occupation_activity': 'profile.occupation_activity',
    'average_steps_per_day': 'profile.average_steps_per_day', 'bmr_method': 'metabolism.bmr_method',
    'manual_bmr_kcal': 'metabolism.manual_bmr_kcal', 'activity_factor': 'metabolism.activity_factor_override',
    'target_eligibility': 'metabolism.target_eligibility', 'tdee_method': 'metabolism.tdee_method',
    'weight_kg': 'measurement.weight_kg', 'measured_at': 'measurement.measured_at',
    'goal_type': 'goal.goal_type', 'goal_target_weight_kg': 'goal.target_weight_kg',
    'goal_target_date': 'goal.target_date', 'calorie_adjustment_kcal': 'goal_rule.adjustment_kcal',
    'calibrated_tdee_kcal': 'calibration.tdee_kcal', 'calibration_period_start': 'calibration.period_start',
    'calibration_period_end': 'calibration.period_end', 'calibration_method_version': 'calibration.method_version',
}


def input_snapshot(state: dict, inputs: dict) -> dict:
    result = {}
    for input_key, key in INPUT_FIELDS.items():
        value = inputs[input_key]
        desc, meta = state['_field_descriptions'][key], dict(state['_field_provenance'][key])
        if input_key == 'calorie_adjustment_kcal' and inputs['custom_calorie_adjustment']:
            key = 'goal.calorie_adjustment_override'
            desc, meta = state['_field_descriptions'][key], dict(state['_field_provenance'][key])
        if input_key == 'activity_factor' and not inputs['custom_activity_factor']:
            meta = {'source': 'calculated', 'source_ref': 'activity-factors-v1', 'effective_at': None,
                    'updated_at': None, 'verification': 'calculated_unvalidated', 'reviewed_at': None,
                    'time_issue': None, 'version': _hash(['activity-factors-v1', inputs['activity_level'], value])}
        elif key in state.get('_pending_fields', ()) or desc['value'] != value:
            proposed_source = 'proposed_calculation' if key.startswith('calibration.') or (
                input_key == 'calorie_adjustment_kcal' and not inputs['custom_calorie_adjustment']) else 'proposed_manual'
            meta.update({'source': proposed_source, 'effective_at': None, 'updated_at': None,
                         'verification': 'unverified' if value is not None else 'not_set', 'reviewed_at': None,
                         'version': _hash(['proposed', key, meta['version'], value])})
        result[input_key] = meta
    if 'age' in inputs:
        result['age'] = {'source': 'calculated', 'source_ref': 'age-on-effective-date-v1',
            'effective_at': inputs['effective_date'], 'updated_at': None, 'reviewed_at': None,
            'verification': 'calculated_unvalidated', 'time_issue': None,
            'version': _hash(['age-on-effective-date-v1', result['birth_date']['version'], inputs['effective_date'], inputs['age']])}
    for name in LOCK_FIELDS:
        key = 'lock.' + name
        value = inputs['locked_fields'].get(name)
        meta = dict(state['_field_provenance'][key])
        if state['_field_descriptions'][key]['value'] != value:
            meta.update({'source': 'proposed_manual', 'effective_at': None, 'updated_at': None,
                         'verification': 'unverified' if value is not None else 'not_set', 'reviewed_at': None,
                         'version': _hash(['proposed', key, meta['version'], value])})
        result['locked_fields.' + name] = meta
    return result


def _item(desc: dict, meta: dict) -> dict:
    return {key: desc[key] for key in ('field', 'group', 'label', 'unit', 'value')} | {
        'metadata': meta, 'can_review': bool(desc['can_review'] and desc['owner_id'] and desc['value'] is not None)}


def current() -> dict:
    from app.application.profile.service import _profile_state
    with connect() as db:
        db.execute('BEGIN')
        state = _profile_state(db)
        target = state['target']
        calculation = None
        if target:
            stored = target['inputs'].get('field_provenance')
            inputs = {key: value for key, value in target['inputs'].items() if key != 'field_provenance'}
            evidence = None
            if stored is not None:
                evidence = []
                for name, meta in stored.items():
                    if name.startswith('locked_fields.'):
                        short = name.split('.', 1)[1]
                        definition = state['_field_descriptions']['lock.' + short]
                        value = inputs['locked_fields'].get(short)
                    elif name == 'age':
                        definition = {'field': 'input.age', 'label': '计算时年龄', 'unit': '岁'}
                        value = inputs['age']
                    else:
                        definition = state['_field_descriptions'][INPUT_FIELDS[name]]
                        value = inputs[name]
                    evidence.append({'field': name, 'label': '实际活动系数' if name == 'activity_factor' else definition['label'],
                        'unit': definition['unit'], 'value': value, 'metadata': meta, 'can_review': False, 'group': '当时输入与上下文'})
            calculation = {'id': target['id'], 'effective_from': target['effective_from'],
                           'created_at': target['created_at'], 'fields': evidence, 'inputs': inputs}
        return {'version': resource_version(db, 0), 'items': [_item(desc, state['_field_provenance'][key])
            for key, desc in state['_field_descriptions'].items()],
            'calculation': calculation}


def review(data: dict) -> dict:
    version = expected_version(data)
    require(data.keys() == {'version', 'field', 'field_version', 'action'}, '请完整提交字段及复核版本')
    key, field_version, action = data['field'], data['field_version'], data['action']
    require(isinstance(key, str) and re.fullmatch(r'[a-z0-9_.]{1,160}', key) is not None, '字段标识无效')
    require(isinstance(field_version, str) and re.fullmatch(r'[0-9a-f]{64}', field_version) is not None, '字段版本无效')
    require(action in ('review', 'unreview'), '复核操作无效')
    from app.application.profile.service import _profile_state
    with POLICY_LOCK, transaction() as db:
        if version != resource_version(db, 0):
            raise ApiError('VERSION_CONFLICT', '个人数据或隐私设置已变化，请重新读取字段后复核', 409)
        state = _profile_state(db)
        require(key in state['_field_descriptions'], '字段不存在')
        desc, meta = state['_field_descriptions'][key], state['_field_provenance'][key]
        if field_version != meta['version']:
            raise ApiError('VERSION_CONFLICT', '字段值或复核状态已变化，请重新读取后核对', 409)
        require(_item(desc, meta)['can_review'], '当前字段不可进行用户复核')
        require((meta['verification'] == 'user_reviewed') == (action == 'unreview'), '当前复核状态不适用此操作')
        stamp = utc_now()
        changed = meta | {'updated_at': stamp, 'verification': 'user_reviewed' if action == 'review' else 'unverified',
                          'reviewed_at': stamp if action == 'review' else None}
        _append(db, desc, changed, action)
    return current()


def history(field: str, limit='20', offset='0') -> dict:
    require(isinstance(field, str) and re.fullmatch(r'[a-z0-9_.]{1,160}', field) is not None, '字段标识无效')
    require(re.fullmatch(r'\d+', str(limit)) is not None and re.fullmatch(r'\d+', str(offset)) is not None, '分页参数须为整数')
    limit, offset = int(limit), int(offset)
    require(1 <= limit <= 50 and 0 <= offset <= 1_000_000, '分页范围无效')
    with connect() as db:
        db.execute('BEGIN')
        from app.application.profile.service import _profile_state
        state = _profile_state(db)
        if field not in state['_field_descriptions']:
            raise ApiError('NOT_FOUND', '字段不存在或关联记录已清除', 404)
        definition = state['_field_descriptions'][field]
        placeholders = ','.join('?' for _ in INITIAL_KEYS)
        selection = f'''user_id=? AND (field_key=? OR (field_key IN ({placeholders})
            AND json_type(value_json,?) IS NOT NULL))'''
        args = (current_user_id(), field, *INITIAL_KEYS, '$."' + field + '"')
        total, revision = db.execute('SELECT COUNT(*),MAX(rowid) FROM profile_field_events WHERE ' + selection, args).fetchone()
        version = _hash([resource_version(db, 0), field, total, revision])
        rows = db.execute('SELECT * FROM profile_field_events WHERE ' + selection + ' ORDER BY rowid DESC LIMIT ? OFFSET ?',
                          (*args, limit, offset))
        items = []
        for row in rows:
            if row['field_key'] in INITIAL_KEYS:
                row = dict(row) | {'field_key': field, 'value_json': as_json(json.loads(row['value_json'])[field]),
                    'group_name': definition['group'], 'label': definition['label'], 'unit': definition['unit']}
            desc = {'field': row['field_key'], 'owner_id': row['owner_id'], 'value': json.loads(row['value_json']),
                    'group': row['group_name'], 'label': row['label'], 'unit': row['unit'], 'can_review': False}
            items.append(_item(desc, _metadata(desc, row)) | {'event_type': row['event_type'], 'recorded_at': row['recorded_at']})
    return {'field': field, 'items': items, 'total': total, 'limit': limit, 'offset': offset, 'version': version}
