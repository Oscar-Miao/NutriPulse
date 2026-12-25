"""Versioned entry-review cues, not clinical thresholds or automatic correction."""
import hashlib
import json
from bisect import bisect_left, bisect_right
from decimal import Decimal
from itertools import groupby

from app.shared.util import current_user_id
from app.shared.measurement_time import measurement_time_ns, format_measurement_time


RULE_VERSION = 'measurement-entry-review-v3-source-revisions'
WINDOW_DAYS = 7
HEIGHT_RULE = {'rule_version': 'height-entry-review-v1', 'difference_cm': 5,
    'notice': '身高相对当前档案改动达到 5 cm 时须核对单位和新旧值。这是录入核对规则，不是医学异常阈值；确认后保存原值，不标记为医学或字段已复核。'}
FIELDS = {'weight_kg': ('体重', 'kg', 'relative_pct', 5),
          'body_fat_pct': ('体脂率', '%', 'absolute', 5),
          'waist_cm': ('腰围', 'cm', 'absolute', 5)}
NOTICE = '仅用于核对录入：比较前后 7 天内各项最近的有效测量。两次体重差达到较小值的 5%、体脂差达 5 个百分点、腰围差达 5 cm，或同刻数值不同时提示。不是医学异常阈值；请核对时间、单位和测量条件，不自动修正或删除数值。未触发提示不代表数值已验证。'


def _moment(value):
    # Legacy records may have no usable timezone. Report unknown instead of
    # assigning the phone/server timezone to a historical measurement.
    return measurement_time_ns(value)


def records(db) -> dict:
    rows = [dict(row) for row in db.execute('''SELECT m.id,m.measured_at,m.weight_kg,m.body_fat_pct,
        m.waist_cm,m.source_type,m.device_sample_id,e.effective_at AS fat_measured_at,
        e.value_json AS fat_recorded_value,e.source_ref AS fat_source_ref
        FROM body_measurements m LEFT JOIN profile_field_events e ON e.rowid=(
            SELECT p.rowid FROM profile_field_events p WHERE p.user_id=m.user_id AND p.owner_id=m.id
            AND p.field_key='measurement.body_fat_pct' ORDER BY p.rowid DESC LIMIT 1)
        WHERE m.user_id=? ORDER BY m.rowid DESC''', (current_user_id(),))]
    current_ids = {row[0] for row in db.execute('SELECT id FROM current_body_measurements WHERE user_id=?', (current_user_id(),))}
    for row in rows:
        moment = _moment(row['measured_at'])
        row['_times'] = {key: moment for key in FIELDS}
        if row['source_type'] != 'manual':
            recorded = json.loads(row['fat_recorded_value']) if row['fat_recorded_value'] is not None else None
            row['_times']['body_fat_pct'] = _moment(row['fat_measured_at']) if recorded == row['body_fat_pct'] else None
    fields = {}
    for key in FIELDS:
        ordered = sorted((row for row in rows if row['id'] in current_ids and row[key] is not None and row['_times'][key] is not None),
                         key=lambda row: row['_times'][key])
        times, groups = [], []
        for moment, group in groupby(ordered, key=lambda row: row['_times'][key]):
            values = sorted(group, key=lambda row: row[key])
            times.append(moment)
            # Keep both extremes, plus another owner when the candidate itself
            # is an extreme. A large same-time batch then remains constant-size.
            groups.append(values[:2] + values[-2:])
        fields[key] = {'times': times, 'groups': groups}
    return {'rows': rows, 'fields': fields}


def evaluate(candidate: dict, existing: dict) -> dict:
    fields = []
    candidate_times = candidate['_times'] if '_times' in candidate else {
        key: measurement_time_ns(candidate['measured_at']) for key in FIELDS}
    for key, (label, unit, metric, threshold) in FIELDS.items():
        value, moment = candidate[key], candidate_times[key]
        entry = {'field': key, 'label': label, 'unit': unit, 'comparisons': [],
                 'status': 'not_recorded' if value is None else 'time_unknown' if moment is None else 'no_comparable_neighbor'}
        if value is not None and moment is not None:
            index = existing['fields'][key]
            times, groups = index['times'], index['groups']
            left, right = bisect_left(times, moment), bisect_right(times, moment)
            neighbors = [('before', left - 1), ('after', right)]
            if left < right:
                neighbors.insert(0, ('same_instant', left))
            for direction, position in neighbors:
                if position < 0 or position >= len(times):
                    continue
                other_time = times[position]
                if abs(moment - other_time) > WINDOW_DAYS * 86400 * 1_000_000_000:
                    continue
                others = [row for row in groups[position] if row['id'] != candidate.get('id')]
                if not others:
                    continue
                row = max(others, key=lambda row: abs(Decimal(str(value)) - Decimal(str(row[key]))))
                delta = Decimal(str(value)) - Decimal(str(row[key]))
                denominator = min(Decimal(str(value)), Decimal(str(row[key])))
                relative = abs(delta) / denominator * 100 if denominator else None
                flagged = delta != 0 and (direction == 'same_instant' or
                    (relative if metric == 'relative_pct' else abs(delta)) >= threshold)
                entry['comparisons'].append({'measurement_id': row['id'], 'value': row[key],
                    'measured_at': format_measurement_time(other_time), 'source_type': row['source_type'],
                    'source_ref': row['fat_source_ref'] if key == 'body_fat_pct' and row['source_type'] != 'manual' else row['device_sample_id'],
                    'direction': direction, 'delta': round(float(delta), 4),
                    'relative_pct': round(float(relative), 4) if relative is not None else None,
                    'requires_review': bool(flagged),
                    'reason': 'same_instant_conflict' if flagged and direction == 'same_instant' else 'large_change' if flagged else None})
            if entry['comparisons']:
                entry['status'] = 'compared'
        fields.append(entry)
    return {'rule_version': RULE_VERSION, 'window_days': WINDOW_DAYS, 'notice': NOTICE,
            'thresholds': {key: {'metric': metric, 'value': threshold,
                'relative_basis': 'smaller_value' if metric == 'relative_pct' else None}
                for key, (_, _, metric, threshold) in FIELDS.items()},
            'requires_review': any(item['requires_review'] for field in fields for item in field['comparisons']),
            'fields': fields}


def preview(db, candidate: dict, version: str) -> dict:
    review = evaluate(candidate, records(db))
    result = {'candidate': candidate, 'version': version, 'review': review}
    result['input_fingerprint'] = hashlib.sha256(json.dumps(result, ensure_ascii=False,
        sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return result
