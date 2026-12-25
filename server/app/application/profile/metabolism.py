"""Preview and explicitly confirm BMR sources and persistent nutrient locks."""
import hashlib
import json
import re
from decimal import Decimal

from app.application.profile.service import (_goal_inputs, _calculate_target, _persist_target,
                                             _profile_state, get_profile)
from app.application.profile import provenance
from app.infrastructure.agent.sharing import POLICY_LOCK
from app.infrastructure.db.database import connect, transaction
from app.shared.errors import ApiError, require
from app.shared.resource_version import expected_version, resource_version
from app.shared.util import current_user_id, as_json, number, utc_now


def _values(data: dict) -> dict:
    required = {'bmr_method', 'manual_bmr_kcal', 'activity_factor_override', 'locked_fields', 'version', 'target_eligibility'}
    require(required <= data.keys() and data.keys() <= required | {'preview_fingerprint'}, '请完整提交代谢设置和版本')
    eligibility = data['target_eligibility']
    require(eligibility in ('unknown', 'eligible', 'pregnancy_lactation', 'special_condition'), '自动目标适用范围无效')
    method = data['bmr_method']
    require(method in ('mifflin', 'manual'), 'BMR 方式无效')
    manual = data['manual_bmr_kcal']
    if manual is not None:
        require(type(manual) in (int, float), '手工 BMR 须为数字')
        manual = number(manual, '手工 BMR', 0, 1_000_000)
        require(manual > 0, '手工 BMR 须大于零')
    require(method != 'manual' or manual is not None, '手工模式需填写 BMR')
    factor = data['activity_factor_override']
    if factor is not None:
        require(type(factor) in (int, float), '自定义活动系数须为数字')
        factor = number(factor, '自定义活动系数', 1, 5)
    raw = data['locked_fields']
    allowed = {'kcal', 'carb_g', 'protein_g', 'fat_g', 'fiber_g', 'water_ml'}
    require(isinstance(raw, dict) and raw.keys() <= allowed, '锁定目标字段无效')
    locks = {}
    for key, value in raw.items():
        require(type(value) in (int, float), f'{key} 须为数字')
        parsed = number(value, key, 0, 1_000_000)
        if key in ('kcal', 'water_ml'):
            require(parsed > 0, f'{key} 须大于零')
        if key == 'water_ml':
            require(parsed.is_integer(), '饮水目标须为整数毫升')
        locks[key] = int(parsed) if key == 'water_ml' else parsed
    nutrients = ('carb_g', 'protein_g', 'fat_g')
    energy = sum((Decimal(str(locks[key])) * multiplier for key, multiplier in
                  zip(nutrients, (Decimal(4), Decimal(4), Decimal(9))) if key in locks), Decimal(0))
    all_macros = all(key in locks for key in nutrients)
    if all_macros:
        require(energy > 0, '三项宏量全部锁定时，总供能须大于零')
        if 'kcal' in locks:
            require(abs(Decimal(str(locks['kcal'])) - energy) <= 1,
                    '三项宏量与总热量全部锁定时，供能差须在 1 kcal 的显示舍入范围内')
    elif 'kcal' in locks:
        require(energy <= Decimal(str(locks['kcal'])), '锁定宏量供能不能超过锁定总热量')
    return {'bmr_method': method, 'manual_bmr_kcal': manual, 'activity_factor_override': factor,
            'locked_fields': locks, 'target_eligibility': eligibility}


def _preview(db, state: dict, values: dict) -> dict:
    profile = state['profile'] | {'profile_version': state['profile']['profile_version'] + 1}
    profile['version'] = resource_version(db, profile['profile_version'])
    candidate = state | {'profile': profile, 'metabolism': state['metabolism'] | values | {'version': profile['version']}}
    inputs, missing = _goal_inputs(candidate, state['goal']['goal_type'] if state['goal'] else None)
    if state['goal']:
        proposed = _calculate_target(inputs) if not missing else None
    else:
        missing.append('阶段目标')
        proposed = None
    fingerprint = hashlib.sha256(json.dumps({
        'current_version': state['profile']['version'], 'inputs': inputs, 'values': values,
        'goal_id': state['goal']['id'] if state['goal'] else None,
        'target_id': state['target']['id'] if state['target'] else None,
    }, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    return {'settings': values, 'inputs': inputs, 'proposed_target': proposed, 'current_target': state['target'],
            'missing_fields': missing,
            'can_save': not missing or state['target'] is None or values['target_eligibility'] != 'eligible',
            'input_fingerprint': fingerprint}


def preview(data: dict) -> dict:
    version, values = expected_version(data), _values(data)
    with connect() as db:
        db.execute('BEGIN')
        state = _profile_state(db)
        if state['profile']['version'] != version:
            raise ApiError('VERSION_CONFLICT', '基础资料或代谢设置已变化，请重新读取', 409)
        return _preview(db, state, values)


def update(data: dict) -> dict:
    version, values = expected_version(data), _values(data)
    fingerprint = data.get('preview_fingerprint')
    require(isinstance(fingerprint, str) and re.fullmatch(r'[0-9a-f]{64}', fingerprint) is not None,
            '请先预览并确认代谢设置')
    with POLICY_LOCK, transaction() as db:
        state = _profile_state(db)
        if state['profile']['version'] != version:
            raise ApiError('VERSION_CONFLICT', '基础资料或代谢设置已变化，请重新读取', 409)
        proposal = _preview(db, state, values)
        if proposal['input_fingerprint'] != fingerprint:
            raise ApiError('VERSION_CONFLICT', '测量、目标或当前设置已变化，请重新预览', 409)
        require(proposal['can_save'], '新设置缺少必要资料，现有目标未改变：' + '、'.join(proposal['missing_fields']))
        stamp = utc_now()
        db.execute('''UPDATE profiles SET bmr_method=?,manual_bmr_kcal=?,activity_factor_override=?,target_locks_json=?,
            target_eligibility=?,target_eligibility_checked_at=?,
            profile_version=profile_version+1,updated_at=? WHERE user_id=?''',
                   (values['bmr_method'], values['manual_bmr_kcal'], values['activity_factor_override'],
                    as_json(values['locked_fields']), values['target_eligibility'],
                    stamp if values['target_eligibility'] != 'unknown' else None, stamp, current_user_id()))
        if values['target_eligibility'] != 'eligible':
            db.execute('UPDATE nutrition_targets SET suspended_at=? WHERE user_id=? AND suspended_at IS NULL',
                       (stamp, current_user_id()))
        keys = {'metabolism.' + key for key in provenance.METABOLISM_FIELDS if key != 'tdee_method'}
        keys.update('lock.' + key for key in provenance.LOCK_FIELDS)
        provenance.record_changes(db, state, _profile_state(db), keys, 'manual')
        if proposal['proposed_target'] is not None:
            inputs, _ = _goal_inputs(_profile_state(db), state['goal']['goal_type'])
            _persist_target(db, proposal['proposed_target'], inputs, state['goal']['id'])
    return get_profile()
