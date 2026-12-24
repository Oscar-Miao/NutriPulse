"""Explicitly reviewed, snapshot-based calibration of observed average TDEE."""
import hashlib
import json
import math
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.application.profile.service import _profile_state, _goal_inputs, _calculate_target, _persist_target, get_profile
from app.application.profile import provenance
from app.domain.calibration import METHOD_VERSION, observed_energy_balance
from app.infrastructure.agent.sharing import POLICY_LOCK
from app.infrastructure.db.database import connect, transaction
from app.shared.errors import ApiError, require
from app.shared.measurement_time import measurement_time_key
from app.shared.resource_version import expected_version, resource_version
from app.shared.util import current_user_id, as_json, new_id, today, utc_now


def _fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _options(data: dict) -> dict:
    action = data.get('action')
    require(action in ('calibrate', 'use_activity_factor'), '校准操作无效')
    allowed = {'action', 'version', 'preview_fingerprint'}
    options = {'action': action}
    if action == 'calibrate':
        allowed |= {'days', 'intake_complete', 'measurements_reviewed'}
        require(type(data.get('days')) is int and 14 <= data['days'] <= 28, '观测窗口须为 14–28 天的整数')
        require(type(data.get('intake_complete')) is bool and type(data.get('measurements_reviewed')) is bool,
                '请明确填写摄入完整性及测量复核状态')
        options.update({key: data[key] for key in ('days', 'intake_complete', 'measurements_reviewed')})
    require(data.keys() <= allowed, '校准请求字段无效')
    return options


def _snapshot(db, state: dict, options: dict) -> tuple[dict, list[str]]:
    end = date.fromisoformat(today(state['profile']['timezone'])) - timedelta(days=1)
    start = end - timedelta(days=options['days'] - 1)
    zone = ZoneInfo(state['profile']['timezone'])
    meals = [dict(row) for row in db.execute('''SELECT m.id,m.local_date,m.revision,COUNT(i.id) AS item_count,
        SUM(i.kcal) AS kcal FROM meals m LEFT JOIN meal_items i ON i.meal_id=m.id
        WHERE m.user_id=? AND m.status='CONSUMED' AND m.deleted_at IS NULL
          AND m.local_date BETWEEN ? AND ? GROUP BY m.id ORDER BY m.local_date,m.id''',
                                           (current_user_id(), start.isoformat(), end.isoformat()))]
    totals = {}
    issues = []
    for meal in meals:
        if meal['item_count'] == 0:
            issues.append('实吃餐食存在无明细记录，请先核对')
            continue
        require(isinstance(meal['kcal'], (int, float)) and math.isfinite(meal['kcal']) and meal['kcal'] >= 0,
                '实吃热量存在无效值，不能用于校准')
        totals[meal['local_date']] = totals.get(meal['local_date'], 0.0) + meal['kcal']
    require(all(math.isfinite(value) for value in totals.values()), '每日实吃热量超出计算范围')
    daily = [{'local_date': (start + timedelta(days=index)).isoformat(),
              'kcal': totals.get((start + timedelta(days=index)).isoformat())} for index in range(options['days'])]
    missing_dates = [row['local_date'] for row in daily if row['kcal'] is None]
    if missing_dates:
        issues.append('存在未记录实吃的日期；空白日不能视为零摄入')
    selected, unused = {}, []
    fat_sources = {row['owner_id']: row for row in db.execute('''SELECT e.* FROM profile_field_events e
        WHERE e.user_id=? AND e.field_key='measurement.body_fat_pct' AND e.rowid=(SELECT MAX(current.rowid)
          FROM profile_field_events current WHERE current.user_id=e.user_id AND current.field_key=e.field_key
          AND current.owner_id=e.owner_id)''', (current_user_id(),))}
    raw_rows = db.execute('''SELECT b.id,b.measured_at,b.measured_at_key,b.weight_kg,b.body_fat_pct,b.source_type,b.device_sample_id,
        s.local_date AS device_local_date,s.start_at AS device_weight_time,s.value AS device_weight_value FROM current_body_measurements b
        LEFT JOIN device_samples s ON s.id=b.device_sample_id WHERE b.user_id=?
        ORDER BY b.measured_at_key DESC,b.sequence DESC''', (current_user_id(),))
    for row in raw_rows:
        info = {key: row[key] for key in ('id', 'source_type', 'device_sample_id')}
        info['source_sample_ids'] = [row['device_sample_id']] if row['device_sample_id'] and row['device_local_date'] is not None else []
        stamp = row['measured_at']
        info['measured_at'] = stamp if isinstance(stamp, str) else None
        if row['measured_at_key'] is None:
            unused.append(info | {'reason': '时间缺少时区或无法核实，未参与校准'})
            continue
        moment = datetime.fromisoformat(stamp)
        try:
            day = moment.astimezone(zone).date()
        except (ValueError, OverflowError):
            unused.append(info | {'reason': '时间超出可转换范围'})
            continue
        device_day = row['device_local_date']
        in_window = start <= day <= end
        if not in_window and not (device_day and start.isoformat() <= device_day <= end.isoformat()):
            continue
        if row['source_type'] != 'manual' and not row['device_sample_id']:
            unused.append(info | {'reason': '设备派生测量缺少源样本，未参与校准'})
            continue
        if row['device_sample_id'] and device_day != day.isoformat():
            unused.append(info | {'reason': '设备样本日期与测量时刻不一致或样本已缺失'})
            continue
        if row['device_sample_id']:
            source_key = measurement_time_key(row['device_weight_time'])
            if source_key is None:
                unused.append(info | {'reason': '设备源体重时刻无法核实'})
                continue
            if source_key != row['measured_at_key'] or row['device_weight_value'] != row['weight_kg']:
                unused.append(info | {'reason': '设备源样本与派生体重记录不一致，请重新同步'})
                continue
        require(isinstance(row['weight_kg'], (int, float)) and math.isfinite(row['weight_kg']) and row['weight_kg'] > 0,
                '测量体重存在无效值，不能用于校准')
        fat = row['body_fat_pct']
        require(fat is None or isinstance(fat, (int, float)) and math.isfinite(fat), '体脂测量存在无效值，不能用于校准')
        info.update({'local_date': day.isoformat(), 'day_index': (day - start).days,
                     'weight_kg': row['weight_kg'], 'body_fat_pct': fat})
        if row['device_sample_id'] and fat is not None:
            evidence = fat_sources.get(row['id'])
            if evidence is None or evidence['sample_id'] is None or json.loads(evidence['value_json']) != fat:
                info['pairing_issue'] = '设备体脂的独立来源未核实，不能视为同次测量'
            else:
                info['source_sample_ids'].append(evidence['sample_id'])
                info['body_fat_source'] = {'field_event_id': evidence['id'], 'sample_id': evidence['sample_id'],
                    'measured_at': evidence['effective_at'], 'verification': evidence['verification']}
                fat_key = measurement_time_key(evidence['effective_at'])
                if fat_key is None:
                    info['pairing_issue'] = '设备体脂测量时刻无法核实，不能视为同次测量'
                elif fat_key != row['measured_at_key']:
                    info['pairing_issue'] = '体脂与体重来自不同时刻，未作为同次配对数据'
        if day.isoformat() in selected:
            unused.append(info | {'reason': '同一日期已有时间较晚的测量'})
        else:
            selected[day.isoformat()] = info
    used = []
    for point in sorted(selected.values(), key=lambda row: row['day_index']):
        if point.get('pairing_issue'):
            unused.append(point | {'reason': point['pairing_issue']})
        elif point['body_fat_pct'] is None or not 0 < point['body_fat_pct'] < 100:
            unused.append(point | {'reason': '同一次测量缺少可用于两组分计算的体脂值'})
        else:
            used.append(point)
    coverage = len(used) >= 7 and used[0]['day_index'] <= 2 and used[-1]['day_index'] >= options['days'] - 3
    if not coverage:
        issues.append('至少需 7 个不同日期的体重/体脂测量，且窗口首末 3 天各有一次')
    result = None
    if coverage and not missing_dates and not issues:
        mean_intake = sum(row['kcal'] for row in daily) / options['days']
        if mean_intake <= 0:
            issues.append('整个观测期摄入为零不适用此校准方法')
        else:
            result = observed_energy_balance(used, mean_intake)
            if result['tdee_kcal'] <= 0:
                issues.append('估算消耗不是正值，请核对摄入与测量')
    snapshot = {'method_version': METHOD_VERSION, 'timezone': state['profile']['timezone'],
                'measurement_selection_version': 'current-source-revisions-v1',
                'period_start': start.isoformat(), 'period_end': end.isoformat(), 'days': options['days'],
                'daily_intake': daily, 'missing_intake_dates': missing_dates, 'meals': meals,
                'used_measurements': used, 'unused_measurements': unused, 'result': result,
                'intake_complete': options['intake_complete'], 'measurements_reviewed': options['measurements_reviewed']}
    return snapshot, list(dict.fromkeys(issues))


def _preview(db, state: dict, options: dict) -> dict:
    future = state['profile'] | {'profile_version': state['profile']['profile_version'] + 1}
    future['version'] = resource_version(db, future['profile_version'])
    missing, snapshot = [], None
    if options['action'] == 'calibrate':
        snapshot, missing = _snapshot(db, state, options)
        if not options['intake_complete']:
            missing.append('请确认每天的全部实吃摄入已完整记录')
        if not options['measurements_reviewed']:
            missing.append('请复核测量时间、来源和明显异常')
        result = snapshot['result']
        source_hash = _fingerprint(snapshot)
        calibration = {'id': None, 'period_start': snapshot['period_start'], 'period_end': snapshot['period_end'],
                       'tdee_kcal': result['tdee_kcal'], 'method_version': METHOD_VERSION,
                       'source_fingerprint': source_hash} if result else None
        method = 'trend' if calibration else state['metabolism']['tdee_method']
        if calibration is None:
            calibration = state['calibration']
        if state['goal'] is None:
            missing.append('请先完善代谢设置并选择阶段目标')
    else:
        calibration, source_hash, method = None, None, 'activity'
        if state['metabolism']['tdee_method'] == 'activity':
            missing.append('当前已使用活动系数估算')
    candidate = state | {'profile': future, 'calibration': calibration,
                         'metabolism': state['metabolism'] | {'tdee_method': method,
                            'active_calibration_id': None, 'version': future['version']}}
    goal_type = state['goal']['goal_type'] if state['goal'] else None
    inputs, target_missing = _goal_inputs(candidate, goal_type)
    proposed = None
    if not target_missing and goal_type and not missing:
        proposed = _calculate_target(inputs)
        if options['action'] == 'calibrate' and not proposed['bmr_kcal'] <= calibration['tdee_kcal'] <= 5 * proposed['bmr_kcal']:
            missing.append('校准消耗超出本应用的 1–5 倍 BMR 范围，请核对记录或寻求专业指导')
            proposed = None
    missing += target_missing
    # Explicitly restoring the source may leave an incomplete profile without a target.
    can_apply = not missing if options['action'] == 'calibrate' else (
        state['metabolism']['tdee_method'] == 'trend' and (proposed is not None or state['target'] is None))
    fingerprint = _fingerprint({'version': state['profile']['version'], 'options': options,
        'inputs': inputs, 'source_fingerprint': source_hash,
        'current_target': state['target']['id'] if state['target'] else None,
        'current_goal': state['goal']['id'] if state['goal'] else None})
    return {'action': options['action'], 'can_apply': can_apply, 'missing_fields': list(dict.fromkeys(missing)),
            'snapshot': snapshot, 'inputs': inputs, 'current_target': state['target'],
            'proposed_target': proposed, 'source_fingerprint': source_hash, 'input_fingerprint': fingerprint}


def preview(data: dict) -> dict:
    version, options = expected_version(data), _options(data)
    with connect() as db:
        db.execute('BEGIN')
        state = _profile_state(db)
        if version != state['profile']['version']:
            raise ApiError('VERSION_CONFLICT', '代谢资料已变化，请重新读取后预览', 409)
        return _preview(db, state, options)


def apply(data: dict) -> dict:
    version, options = expected_version(data), _options(data)
    fingerprint = data.get('preview_fingerprint')
    require(isinstance(fingerprint, str) and re.fullmatch(r'[0-9a-f]{64}', fingerprint) is not None, '请先预览并确认校准')
    with POLICY_LOCK, transaction() as db:
        state = _profile_state(db)
        if version != state['profile']['version']:
            raise ApiError('VERSION_CONFLICT', '代谢资料已变化，请重新读取后预览', 409)
        proposal = _preview(db, state, options)
        if fingerprint != proposal['input_fingerprint']:
            raise ApiError('VERSION_CONFLICT', '观测数据、目标或日期已变化，请重新预览后确认', 409)
        require(proposal['can_apply'], '当前不能采用此校准：' + '、'.join(proposal['missing_fields']))
        ident, method = None, 'activity'
        if options['action'] == 'calibrate':
            ident, method = new_id(), 'trend'
            snapshot = proposal['snapshot']
            db.execute('''INSERT INTO metabolic_calibrations(id,user_id,period_start,period_end,tdee_kcal,
                method_version,source_fingerprint,snapshot_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)''',
                (ident, current_user_id(), snapshot['period_start'], snapshot['period_end'], snapshot['result']['tdee_kcal'],
                 METHOD_VERSION, proposal['source_fingerprint'], as_json(snapshot), utc_now()))
            db.executemany('INSERT INTO metabolic_calibration_meals(calibration_id,meal_id) VALUES (?,?)',
                           [(ident, row['id']) for row in snapshot['meals']])
            measurement_ids = {row['id'] for row in snapshot['used_measurements'] + snapshot['unused_measurements']}
            db.executemany('INSERT INTO metabolic_calibration_measurements(calibration_id,measurement_id) VALUES (?,?)',
                           [(ident, measurement_id) for measurement_id in sorted(measurement_ids)])
            sample_ids = {sample_id for row in snapshot['used_measurements'] + snapshot['unused_measurements']
                          for sample_id in row['source_sample_ids']}
            db.executemany('INSERT INTO metabolic_calibration_source_samples(calibration_id,sample_id) VALUES (?,?)',
                           [(ident, sample_id) for sample_id in sorted(sample_ids)])
        db.execute('''UPDATE profiles SET tdee_method=?,active_calibration_id=?,profile_version=profile_version+1,
            updated_at=? WHERE user_id=?''', (method, ident, utc_now(), current_user_id()))
        after = _profile_state(db)
        provenance.record_changes(db, state, after, {'metabolism.tdee_method'}, 'manual')
        provenance.record_changes(db, state, after, ('calibration.' + key for key in provenance.CALIBRATION_FIELDS), 'calculated')
        if proposal['proposed_target']:
            inputs, _ = _goal_inputs(_profile_state(db), state['goal']['goal_type'])
            _persist_target(db, proposal['proposed_target'], inputs, state['goal']['id'])
    return get_profile()


def history() -> dict:
    with connect() as db:
        db.execute('BEGIN')
        state = _profile_state(db)
        rows = [dict(row) for row in db.execute('''SELECT id,period_start,period_end,tdee_kcal,method_version,
            created_at FROM metabolic_calibrations WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT 20''', (current_user_id(),))]
        return {key: state[key] for key in ('metabolism', 'calibration', 'target', 'goal')} | {'items': rows}


def detail(ident: str) -> dict:
    require(isinstance(ident, str) and re.fullmatch(r'[0-9a-f]{32}', ident) is not None, '校准标识无效')
    with connect() as db:
        row = db.execute('SELECT * FROM metabolic_calibrations WHERE id=? AND user_id=?', (ident, current_user_id())).fetchone()
    if row is None:
        raise ApiError('NOT_FOUND', '校准记录不存在或已清除', 404)
    record = dict(row)
    record['snapshot'] = json.loads(record.pop('snapshot_json'))
    return record
