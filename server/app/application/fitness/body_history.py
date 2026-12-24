"""Source declarations and append-only received versions of body samples."""
import base64
import hashlib
import json
import re

from app.infrastructure.db.database import connect
from app.shared.errors import ApiError, require
from app.shared.measurement_time import measurement_time_key
from app.shared.resource_version import expected_version, resource_version
from app.shared.util import current_user_id, as_json, new_id, utc_now


def source_metadata(value) -> dict | None:
    if value is None:
        return None
    require(isinstance(value, dict) and value.keys() == {'record_id', 'app_id', 'last_modified_at',
            'client_record_id', 'client_record_version', 'recording_method', 'device'}, '身体样本来源字段无效')
    for key in ('record_id', 'app_id', 'client_record_id'):
        item = value[key]
        require(item is None or isinstance(item, str) and 1 <= len(item) <= 256 and
                item.strip() and all(ord(ch) >= 32 for ch in item), '来源标识须为非空文本或空值')
    require(value['last_modified_at'] is None or measurement_time_key(value['last_modified_at']) is not None,
            '来源修改时间须包含时区且小数秒最多 9 位')
    version, method = value['client_record_version'], value['recording_method']
    require(version is None or type(version) is int and 0 <= version <= 9_223_372_036_854_775_807, '来源记录版本无效')
    require(method is None or type(method) is int and 0 <= method <= 3, '来源录入方式无效')
    device = value['device']
    if device is not None:
        require(isinstance(device, dict) and device.keys() == {'type', 'manufacturer', 'model'}, '来源设备字段无效')
        require(type(device['type']) is int and 0 <= device['type'] <= 1000, '来源设备类型无效')
        for key in ('manufacturer', 'model'):
            require(device[key] is None or isinstance(device[key], str) and len(device[key]) <= 100 and
                    all(ord(ch) >= 32 for ch in device[key]), '来源设备名称无效')
    return value


def record(db, sample_id: str, snapshot: dict, *, metadata_supplied: bool) -> None:
    prior = db.execute('''SELECT revision,snapshot_json FROM device_body_sample_versions
        WHERE sample_id=? ORDER BY revision DESC LIMIT 1''', (sample_id,)).fetchone()
    if prior is not None:
        previous = json.loads(prior['snapshot_json'])
        old, new = previous['source_metadata'], snapshot['source_metadata']
        core_changed = any(previous[key] != snapshot[key] for key in ('value', 'local_date', 'end_at')) or (
            measurement_time_key(previous['start_at']) != measurement_time_key(snapshot['start_at']))
        if old is not None:
            if new is None or core_changed and not metadata_supplied:
                raise ApiError('VERSION_CONFLICT', '该身体样本已有来源版本，请携带当前来源元数据重新同步', 409)
            for key in ('record_id', 'app_id'):
                if old[key] is not None and new[key] != old[key]:
                    raise ApiError('VERSION_CONFLICT', '同一身体样本不能改变来源记录或应用身份', 409)
            old_time, new_time = measurement_time_key(old['last_modified_at']), measurement_time_key(new['last_modified_at'])
            same_client = old['client_record_id'] is not None and old['client_record_id'] == new['client_record_id']
            old_version, new_version = old['client_record_version'], new['client_record_version']
            version_known = same_client and old_version is not None and new_version is not None
            if old_time is not None and (new_time is None or new_time < old_time) or (
                    version_known and new_version < old_version):
                raise ApiError('VERSION_CONFLICT', '身体样本来源版本已更新，旧批次不能覆盖，请重新读取来源', 409)
            advances = old_time is not None and new_time is not None and new_time > old_time or (
                version_known and new_version > old_version)
            version_guarded = old_time is not None or old['client_record_id'] is not None and old_version is not None
            if core_changed and version_guarded and not advances:
                raise ApiError('VERSION_CONFLICT', '相同来源版本不能携带不同的身体测量内容', 409)
        if previous == snapshot:
            return
    revision = prior['revision'] + 1 if prior is not None else 0
    digest = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()
    db.execute('''INSERT INTO device_body_sample_versions(id,connection_id,sample_id,revision,snapshot_json,
        input_hash,capture_kind,received_at) VALUES (?,?,?,?,?,?,'received',?)''',
        (new_id(), db.execute('SELECT connection_id FROM device_samples WHERE id=?', (sample_id,)).fetchone()[0],
         sample_id, revision, as_json(snapshot), digest, utc_now()))


def history(connection_id: str, limit='20', cursor=None) -> dict:
    if isinstance(limit, str):
        require(re.fullmatch('[0-9]{1,3}', limit) is not None, '历史条数须为 1–100 的整数')
        limit = int(limit)
    else:
        require(type(limit) is int, '历史条数须为整数')
    require(1 <= limit <= 100, '历史条数须为 1–100')
    position = None
    if cursor is not None:
        require(isinstance(cursor, str) and re.fullmatch('[A-Za-z0-9_-]{1,512}', cursor) is not None, '身体样本历史游标无效')
        try:
            position = json.loads(base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True))
        except ValueError as error:
            raise ApiError('VALIDATION_ERROR', '身体样本历史游标无法解码') from error
        require(isinstance(position, dict) and position.keys() == {'version', 'connection_id', 'after'} and
                position['connection_id'] == connection_id and type(position['after']) is int and
                1 <= position['after'] <= 9_223_372_036_854_775_807,
                '身体样本历史游标内容无效')
        expected_version(position)
    with connect() as db:
        db.execute('BEGIN')
        connection = db.execute('SELECT provider,status,body_history_revision FROM device_connections WHERE id=? AND user_id=?',
                                (connection_id, current_user_id())).fetchone()
        if connection is None:
            raise ApiError('NOT_FOUND', '设备连接不存在', 404)
        version = resource_version(db, connection['body_history_revision'])
        if position is not None and position['version'] != version:
            raise ApiError('VERSION_CONFLICT', '身体样本历史已变化，请重新读取后再翻页', 409)
        where, args = 'connection_id=?', [connection_id]
        if position is not None:
            require(db.execute('SELECT 1 FROM device_body_sample_versions WHERE connection_id=? AND sequence=?',
                               (connection_id, position['after'])).fetchone() is not None, '身体样本游标未指向有效记录')
            where += ' AND sequence<?'
            args.append(position['after'])
        rows = [dict(row) for row in db.execute(f'''SELECT id,sequence,revision,snapshot_json,capture_kind,received_at,
            (SELECT sync_excluded FROM device_samples WHERE id=device_body_sample_versions.sample_id) AS excluded_from_current
            FROM device_body_sample_versions WHERE {where} ORDER BY sequence DESC LIMIT ?''', (*args, limit + 1))]
        more, rows = len(rows) > limit, rows[:limit]
        next_cursor = base64.urlsafe_b64encode(as_json({'version': version, 'connection_id': connection_id,
            'after': rows[-1]['sequence']}).encode()).decode().rstrip('=') if more else None
        total = db.execute('SELECT COUNT(*) FROM device_body_sample_versions WHERE connection_id=?', (connection_id,)).fetchone()[0]
        for row in rows:
            row.pop('sequence')
            row['snapshot'] = json.loads(row.pop('snapshot_json'))
            row['time_status'] = 'known' if measurement_time_key(row['snapshot']['start_at']) is not None else 'unknown'
            row['excluded_from_current'] = bool(row['excluded_from_current'])
        return {'items': rows, 'total': total, 'limit': limit, 'version': version, 'next_cursor': next_cursor,
                'provider': connection['provider'], 'connection_status': connection['status'],
                'notice': '记录展示同步端提供的来源信息；设备型号不能证明来自同一台设备。迁移基线未补造旧值或接收时间。'}
