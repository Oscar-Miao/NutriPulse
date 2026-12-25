"""Atomic, versioned Health Connect body-page delivery and explicit rescan."""
import hashlib
import json
import re

from app.infrastructure.db.database import connect, transaction
from app.shared.errors import ApiError, require
from app.shared.measurement_time import measurement_time_key
from app.shared.resource_version import expected_version, resource_version
from app.shared.util import current_user_id, as_json, utc_now


TYPES = ('body_weight', 'body_fat')
PREFIX = {'body_weight': 'hc-weight-', 'body_fat': 'hc-fat-'}
PERMISSIONS = {'body_weight': 'android.permission.health.READ_WEIGHT', 'body_fat': 'android.permission.health.READ_BODY_FAT'}
HISTORY_PERMISSION = 'android.permission.health.READ_HEALTH_DATA_HISTORY'


def _cursor(value):
    if value is None:
        return None
    require(isinstance(value, dict) and value.keys() == {'phase', 'changes_token', 'page_token', 'run_id',
            'start_at', 'end_at', 'history_mode'}, '身体同步游标字段无效')
    require(value['phase'] in ('SNAPSHOT', 'CHANGES') and value['history_mode'] in ('all', 'recent'), '身体同步游标阶段无效')
    for key in ('changes_token', 'page_token'):
        item = value[key]
        require(item is None and key == 'page_token' or isinstance(item, str) and 1 <= len(item) <= 65536, '身体同步平台游标无效')
    run = value['run_id']
    require(run is None or isinstance(run, str) and re.fullmatch('[0-9a-f]{32}', run) is not None, '身体同步批次标识无效')
    end_key = measurement_time_key(value['end_at'])
    require(end_key is not None, '身体同步范围结束时刻无效')
    start = value['start_at']
    start_key = measurement_time_key(start)
    require(start is None and value['history_mode'] == 'all' or start_key is not None and start_key < end_key, '身体同步范围开始时刻无效')
    if value['phase'] == 'SNAPSHOT':
        require(run is not None and value['page_token'] is not None, '历史读取游标缺少批次或下一页')
    else:
        require(value['page_token'] is None, '变更流不能携带历史页游标')
    return value


def prepare(page, key: str | None, data: dict) -> dict:
    require(isinstance(page, dict) and page.keys() == {'version', 'record_type', 'before_cursor', 'after_cursor', 'complete'},
            '身体同步页字段无效')
    version = expected_version(page)
    kind = page['record_type']
    require(isinstance(kind, str) and kind in TYPES, '身体同步类型无效')
    require(isinstance(key, str) and re.fullmatch('[0-9a-f]{32}', key) is not None, '身体同步须携带原始请求键')
    require(type(page['complete']) is bool, '身体同步完成标记无效')
    before, after = _cursor(page['before_cursor']), _cursor(page['after_cursor'])
    require(after is not None, '身体同步不能提交空的后续游标')
    if before is None:
        require(not page['complete'] and after['run_id'] is not None, '初次读取必须先取得历史和变更流')
    else:
        require(all(after[field] == before[field] for field in ('start_at', 'end_at', 'history_mode')), '同步中不能改变读取范围或授权模式')
        if before['phase'] == 'SNAPSHOT':
            require(not page['complete'] and after['run_id'] == before['run_id'] and
                    after['changes_token'] == before['changes_token'], '历史续传不能改变变更起点或批次')
            require(after['page_token'] != before['page_token'], '历史页游标没有推进')
        else:
            require(after['phase'] == 'CHANGES' and after['run_id'] == (None if page['complete'] else before['run_id']),
                    '变更续传阶段或批次不一致')
            require(page['complete'] or after['changes_token'] != before['changes_token'], '未完成的变更页必须推进游标')
    digest = hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return {'version': version, 'kind': kind, 'before': before, 'after': after, 'complete': page['complete'], 'mode': 'PAGE',
            'key': key, 'digest': digest, 'run': before['run_id'] if before is not None else after['run_id']}


def _connection(db, ident):
    row = db.execute("SELECT id,scopes_json FROM device_connections WHERE id=? AND user_id=? AND provider='health_connect' AND status='ACTIVE'",
                     (ident, current_user_id())).fetchone()
    if row is None:
        raise ApiError('NOT_FOUND', '健康连接不存在或已停止', 404)
    return row


def _state(db, connection, kind):
    row = db.execute('SELECT * FROM device_body_sync_states WHERE connection_id=? AND record_type=?', (connection, kind)).fetchone()
    return {'record_type': kind, 'version': resource_version(db, row['revision']), 'generation': row['generation'],
            'cursor': json.loads(row['cursor_json']) if row['cursor_json'] else None,
            'status': row['status'], 'pages': row['pages'], 'last_page_at': row['last_page_at']}


def context(connection: str) -> dict:
    with connect() as db:
        db.execute('BEGIN')
        _connection(db, connection)
        return {'items': [_state(db, connection, kind) for kind in TYPES]}


def begin(db, connection: str, page: dict):
    connection_row = _connection(db, connection)
    epoch = int(resource_version(db, 0).split(':')[0])
    if int(page['version'].split(':')[0]) != epoch:
        raise ApiError('VERSION_CONFLICT', '个人数据已清空或隐私代次已变化，请重新读取健康同步进度', 409)
    state = _state(db, connection, page['kind'])
    receipt = db.execute('SELECT * FROM device_body_sync_receipts WHERE id=?', (page['key'],)).fetchone()
    if receipt is not None:
        if receipt['connection_id'] != connection or receipt['record_type'] != page['kind'] or receipt['input_hash'] != page['digest'] or receipt['privacy_epoch'] != epoch or receipt['sync_generation'] != state['generation']:
            raise ApiError('VERSION_CONFLICT', '同步请求键不能用于不同的页或隐私代次', 409)
        return json.loads(receipt['result_json'])
    if state['version'] != page['version'] or page['mode'] == 'PAGE' and state['cursor'] != page['before']:
        raise ApiError('VERSION_CONFLICT', '健康同步进度已变化，请重新读取；旧页未提交', 409)
    if page['mode'] == 'PAGE':
        scopes = json.loads(connection_row['scopes_json'])
        if PERMISSIONS[page['kind']] not in scopes:
            raise ApiError('DEVICE_AUTH_EXPIRED', '该数据类型的健康读取授权未确认，请重新授权', 403)
        if (page['after']['history_mode'] == 'all') != (HISTORY_PERMISSION in scopes):
            raise ApiError('DEVICE_AUTH_EXPIRED', '历史读取授权与本页范围不一致，请重新确认授权并重读', 403)
    page['generation'] = state['generation']
    return None


def mark_seen(db, connection, page, external_id):
    if page['run'] is not None:
        db.execute('INSERT OR IGNORE INTO device_body_sync_seen(connection_id,record_type,run_id,external_id) VALUES (?,?,?,?)',
                   (connection, page['kind'], page['run'], external_id))


def obsolete(old, new) -> bool:
    if any(old[key] is not None and old[key] != new[key] for key in ('app_id', 'record_id')):
        return False
    comparisons = []
    old_time, new_time = measurement_time_key(old['last_modified_at']), measurement_time_key(new['last_modified_at'])
    if old_time is not None and new_time is not None:
        comparisons.append((new_time > old_time) - (new_time < old_time))
    if old['client_record_id'] is not None and old['client_record_id'] == new['client_record_id'] and old['client_record_version'] is not None and new['client_record_version'] is not None:
        comparisons.append((new['client_record_version'] > old['client_record_version']) - (new['client_record_version'] < old['client_record_version']))
    if -1 in comparisons and 1 in comparisons:
        raise ApiError('VERSION_CONFLICT', '来源修改时刻与版本号的先后矛盾，请重新核对平台记录', 409)
    return -1 in comparisons


def missing(db, connection, page) -> list[str]:
    if not page['complete'] or page['run'] is None:
        return []
    cursor = page['before']
    where, args = 'measurement_time_key(s.start_at)<measurement_time_key(?)', [cursor['end_at']]
    if cursor['start_at'] is not None:
        where += ' AND measurement_time_key(s.start_at)>=measurement_time_key(?)'
        args.append(cursor['start_at'])
    return [row[0] for row in db.execute(f'''SELECT s.external_id FROM device_samples s
        WHERE s.connection_id=? AND s.sample_type=? AND s.sync_excluded=0 AND substr(s.external_id,1,?)=? AND {where}
        AND NOT EXISTS (SELECT 1 FROM device_body_sync_seen seen WHERE seen.connection_id=s.connection_id
          AND seen.record_type=s.sample_type AND seen.run_id=? AND seen.external_id=s.external_id)''',
        (connection, page['kind'], len(PREFIX[page['kind']]), PREFIX[page['kind']], *args, page['run']))]


def finish(db, connection, page, result: dict):
    state = _state(db, connection, page['kind'])
    revision = int(state['version'].split(':')[1]) + 1
    stamp = utc_now()
    db.execute('''INSERT INTO device_body_sync_states(connection_id,record_type,revision,cursor_json,status,pages,last_page_at)
        VALUES (?,?,?,?,?,?,?) ON CONFLICT(connection_id,record_type) DO UPDATE SET revision=excluded.revision,
        cursor_json=excluded.cursor_json,status=excluded.status,pages=excluded.pages,last_page_at=excluded.last_page_at''',
        (connection, page['kind'], revision, as_json(page['after']), 'SUCCEEDED' if page['complete'] else 'PARTIAL', state['pages'] + 1, stamp))
    if page['complete'] and page['run'] is not None:
        db.execute('DELETE FROM device_body_sync_seen WHERE connection_id=? AND record_type=? AND run_id=?', (connection, page['kind'], page['run']))
    result['sync_version'] = resource_version(db, revision)
    db.execute('INSERT INTO device_body_sync_receipts(id,connection_id,record_type,privacy_epoch,sync_generation,input_hash,result_json,created_at) VALUES (?,?,?,?,?,?,?,?)',
        (page['key'], connection, page['kind'], int(page['version'].split(':')[0]), page['generation'], page['digest'], as_json(result), stamp))


def reset(connection: str, data: dict, key: str | None) -> dict:
    require(data.keys() == {'record_type', 'version'}, '重读请求字段无效')
    version = expected_version(data)
    kind = data['record_type']
    require(isinstance(kind, str) and kind in TYPES, '身体同步类型无效')
    require(isinstance(key, str) and re.fullmatch('[0-9a-f]{32}', key) is not None, '重读进度须携带请求键')
    page = {'version': version, 'kind': kind, 'key': key, 'mode': 'RESET',
            'digest': hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}
    with transaction() as db:
        duplicate = begin(db, connection, page)
        if duplicate is not None:
            return duplicate
        revision = int(version.split(':')[1]) + 1
        db.execute('''UPDATE device_body_sync_states SET revision=?,generation=generation+1,cursor_json=NULL,
            status='NOT_STARTED',pages=0,last_page_at=NULL WHERE connection_id=? AND record_type=?''', (revision, connection, kind))
        db.execute('DELETE FROM device_body_sync_seen WHERE connection_id=? AND record_type=?', (connection, kind))
        result = {'record_type': kind, 'version': resource_version(db, revision), 'reset': True}
        db.execute('INSERT INTO device_body_sync_receipts(id,connection_id,record_type,privacy_epoch,sync_generation,input_hash,result_json,created_at) VALUES (?,?,?,?,?,?,?,?)',
            (key, connection, kind, int(version.split(':')[0]), page['generation'] + 1, page['digest'], as_json(result), utc_now()))
    return result
