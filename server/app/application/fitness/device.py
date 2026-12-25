from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.application.fitness.conflicts import refresh_day
from app.application.profile import provenance
from app.application.fitness import body_history, body_sync
import json
from app.infrastructure.db.database import connect, row_dict, transaction
from app.infrastructure.devices.samples import related_days
from app.shared.errors import ApiError, require
from app.shared.measurement_time import measurement_time_key
from app.shared.util import current_user_id, as_json, new_id, number, utc_now, valid_date


SAMPLE_UNITS = {"active_energy": "kcal", "steps": "count", "heart_rate": "bpm",
                "body_weight": "kg", "body_fat": "percent"}


def connections() -> list[dict]:
    with connect() as db:
        rows = [dict(r) for r in db.execute("""SELECT c.id,c.provider,c.scopes_json,c.status,
            c.last_synced_at,(SELECT COUNT(*) FROM device_samples s WHERE s.connection_id=c.id)
            AS sample_count,(SELECT COUNT(*) FROM device_body_sample_versions h WHERE h.connection_id=c.id)
            AS body_version_count FROM device_connections c WHERE c.user_id=? ORDER BY c.rowid DESC""",
            (current_user_id(),))]
        for row in rows:
            scopes = json.loads(row['scopes_json'])
            row['body_sync'] = [dict(state) for state in db.execute('''SELECT record_type,status,pages,last_page_at,
                json_extract(cursor_json,'$.history_mode') AS history_mode FROM device_body_sync_states WHERE connection_id=?''', (row['id'],))]
            for state in row['body_sync']:
                state['authorized'] = body_sync.PERMISSIONS[state['record_type']] in scopes
        return rows


def connect_device(data: dict) -> dict:
    provider = str(data.get("provider", "")).strip()
    require(provider in ("health_connect", "apple_health", "manual_device_import"), "设备来源无效")
    scopes = data.get('scopes')
    if 'scopes' in data:
        require(isinstance(scopes, list) and len(scopes) <= 32 and all(isinstance(item, str) and
                1 <= len(item) <= 200 and item.strip() and all(ord(ch) >= 32 for ch in item) for item in scopes), '设备授权范围无效')
        require(len(set(scopes)) == len(scopes), '设备授权范围不能重复')
        scopes = sorted(scopes)
    with transaction() as db:
        from app.application.profile.service import _profile_state
        before = _profile_state(db)
        existing = db.execute("""SELECT id,status,scopes_json FROM device_connections WHERE user_id=? AND provider=?
            ORDER BY CASE status WHEN 'ACTIVE' THEN 0 WHEN 'REVOKED' THEN 1 ELSE 2 END,
            rowid DESC LIMIT 1""", (current_user_id(), provider)).fetchone()
        if existing and existing["status"] == "ACTIVE":
            if scopes is not None and json.loads(existing['scopes_json']) != scopes:
                previous = set(json.loads(existing['scopes_json']))
                db.execute('UPDATE device_connections SET scopes_json=? WHERE id=?', (as_json(scopes), existing['id']))
                if provider == 'health_connect':
                    for kind, permission in body_sync.PERMISSIONS.items():
                        if (permission in previous) != (permission in scopes) or (body_sync.HISTORY_PERMISSION in previous) != (body_sync.HISTORY_PERMISSION in scopes):
                            db.execute("""UPDATE device_body_sync_states SET revision=revision+1,generation=generation+1,cursor_json=NULL,
                                status='NOT_STARTED',pages=0,last_page_at=NULL WHERE connection_id=? AND record_type=?""", (existing['id'], kind))
                            db.execute('DELETE FROM device_body_sync_seen WHERE connection_id=? AND record_type=?', (existing['id'], kind))
                provenance.record_changes(db, before, _profile_state(db),
                    ('device.' + existing['id'] + '.' + key for key in provenance.CONNECTION_FIELDS), 'device')
            return {"id": existing["id"], "provider": provider, "status": "ACTIVE"}
        if existing and existing["status"] == "REVOKED":
            db.execute("""UPDATE device_connections SET status='ACTIVE',scopes_json=? WHERE id=?""",
                       (as_json(scopes if scopes is not None else []), existing["id"]))
            provenance.record_changes(db, before, _profile_state(db),
                ('device.' + existing['id'] + '.' + key for key in provenance.CONNECTION_FIELDS), 'manual')
            return {"id": existing["id"], "provider": provider, "status": "ACTIVE"}
        ident = new_id()
        db.execute("""INSERT INTO device_connections(id,user_id,provider,scopes_json,status)
            VALUES (?,?,?,?,?)""", (ident, current_user_id(), provider, as_json(scopes if scopes is not None else []), "ACTIVE"))
        if provider == 'health_connect':
            db.executemany("INSERT INTO device_body_sync_states(connection_id,record_type,status) VALUES (?,?,'NOT_STARTED')",
                           ((ident, kind) for kind in body_sync.TYPES))
        provenance.record_changes(db, before, _profile_state(db),
            ('device.' + ident + '.' + key for key in provenance.CONNECTION_FIELDS), 'manual')
    return {"id": ident, "provider": provider, "status": "ACTIVE"}


def import_samples(connection_id: str, data: dict, idempotency_key: str | None = None) -> dict:
    page = body_sync.prepare(data['sync_page'], idempotency_key, data) if 'sync_page' in data else None
    samples = data.get("samples", [])
    maximum = 1000 if page is not None else 500  # getChanges returns an indivisible platform page.
    require(isinstance(samples, list) and len(samples) <= maximum, f"单次最多导入 {maximum} 条样本")
    stage_active = data.get("stage_active_energy", False)
    require(type(stage_active) is bool, "活动样本分批状态无效")
    activate_dates = data.get("activate_active_dates", [])
    require(isinstance(activate_dates, list) and len(activate_dates) <= 31 and
            all(isinstance(day, str) for day in activate_dates), "活动样本激活日期无效")
    activate_dates = list(dict.fromkeys(valid_date(day) for day in activate_dates))
    batch_id = data.get("sync_batch_id")
    if stage_active or activate_dates:
        require(isinstance(batch_id, str) and 1 <= len(batch_id) <= 128,
                "分批同步标识无效")
    require(page is None or not stage_active and not activate_dates and batch_id is None, '身体变更页不能混用活动批次')
    imported = duplicate = updated = deleted = obsolete = unseen = restored = 0
    affected_days: set[str] = set()
    changed_external_ids: set[str] = set()
    with transaction() as db:
        from app.application.profile.service import _profile_state
        before = _profile_state(db)
        connection = db.execute("SELECT * FROM device_connections WHERE id=? AND user_id=? AND status='ACTIVE'",
                                (connection_id, current_user_id())).fetchone()
        if not connection:
            raise ApiError("NOT_FOUND", "设备连接不存在或已停用", 404)
        if page is not None:
            receipt = body_sync.begin(db, connection_id, page)
            if receipt is not None:
                return receipt
        require(not (stage_active or activate_dates) or connection["provider"] == "health_connect",
                "仅 Health Connect 支持活动样本分批激活")
        timezone_name = db.execute("SELECT timezone FROM users WHERE id=?", (current_user_id(),)).fetchone()[0]
        local_zone = ZoneInfo(timezone_name)
        for sample in samples:
            require(isinstance(sample, dict), "设备样本无效")
            external_id = sample.get('external_id')
            sample_type = sample.get("sample_type")
            require(isinstance(external_id, str) and 1 <= len(external_id) <= 128 and external_id.strip(), "设备样本 ID 无效")
            require(isinstance(sample_type, str) and sample_type in SAMPLE_UNITS, "设备样本类型无效")
            if page is not None:
                require(sample_type == page['kind'], '同步页包含其他数据类型')
                prefix = body_sync.PREFIX[sample_type]
                require(external_id.startswith(prefix) and 1 <= len(external_id) - len(prefix) <= 100 and
                        all(ord(char) >= 32 for char in external_id),
                        '身体同步记录须使用平台原始记录标识')
                if 'deleted' in sample:
                    require(sample['deleted'] is True and sample.keys() == {'external_id', 'sample_type', 'deleted'}, '源删除通知字段无效')
                    old = db.execute('SELECT id,local_date,sample_type FROM device_samples WHERE connection_id=? AND external_id=?',
                                     (connection_id, external_id)).fetchone()
                    if old is not None:
                        require(old['sample_type'] == sample_type, '源删除记录类型不一致')
                        affected_days.add(old['local_date'])
                        changed_external_ids.add(external_id)
                        db.execute('DELETE FROM device_samples WHERE id=?', (old['id'],))
                        deleted += 1
                    continue
            day = valid_date(sample.get("local_date"))
            require(type(sample.get('value')) in (int, float), '设备数值须为数字')
            value = number(sample.get("value"), "设备数值", 0, 100 if sample_type == 'body_fat' else 1_000_000)
            existing = db.execute("""SELECT id,value,local_date,start_at,end_at,sample_type,
                pending_activation,import_batch_id,source_metadata_json,sync_excluded FROM device_samples
                WHERE connection_id=? AND external_id=?""", (connection_id, external_id)).fetchone()
            if existing and existing["sample_type"] != sample_type:
                raise ApiError("VERSION_CONFLICT", "同一设备样本 ID 的类型不能改变", 409)
            if sample_type in ('body_weight', 'body_fat') and existing is None:
                require('start_at' in sample, '新设备身体测量须提供实际测量时刻，不能用导入时间代替')
            stamp = sample.get('start_at', existing['start_at'] if existing else
                               datetime.now(timezone.utc).isoformat(timespec='microseconds'))
            if sample_type in ('body_weight', 'body_fat'):
                require(measurement_time_key(stamp) is not None, '设备身体测量时间须包含时区，且小数秒最多 9 位')
                try:
                    body_day = datetime.fromisoformat(stamp).astimezone(local_zone).date().isoformat()
                except (ValueError, OverflowError) as error:
                    raise ApiError('VALIDATION_ERROR', '身体样本时间超出用户时区可表示范围') from error
                require(body_day == day, '身体样本日期须与用户时区中的实际测量时刻一致')
                source = body_history.source_metadata(sample['source_metadata']) if 'source_metadata' in sample else (
                    json.loads(existing['source_metadata_json']) if existing and existing['source_metadata_json'] is not None else None)
                if page is not None:
                    require('source_metadata' in sample and source is not None and source['record_id'] is not None and
                            external_id == body_sync.PREFIX[sample_type] + source['record_id'], '身体同步页缺少对应的平台来源身份')
                    if page['before'] is None or page['before']['phase'] == 'SNAPSHOT':
                        window = page['after']
                        key = measurement_time_key(stamp)
                        require(key < measurement_time_key(window['end_at']) and (window['start_at'] is None or
                                key >= measurement_time_key(window['start_at'])), '历史页样本超出声明读取范围')
                    body_sync.mark_seen(db, connection_id, page, external_id)
                    if existing and existing['sync_excluded']:
                        db.execute('UPDATE device_samples SET sync_excluded=0 WHERE id=?', (existing['id'],))
                        restored += 1
                    if existing and existing['source_metadata_json'] is not None and body_sync.obsolete(
                            json.loads(existing['source_metadata_json']), source):
                        obsolete += 1
                        continue
                if source and source['app_id'] is not None and source['record_id'] is not None:
                    bound = db.execute('''SELECT id FROM device_samples WHERE connection_id=?
                        AND json_extract(source_metadata_json,'$.app_id')=?
                        AND json_extract(source_metadata_json,'$.record_id')=?''',
                        (connection_id, source['app_id'], source['record_id'])).fetchone()
                    if bound is not None and (existing is None or bound['id'] != existing['id']):
                        raise ApiError('VERSION_CONFLICT', '该来源记录已使用其他同步标识导入，请沿用原标识', 409)
            else:
                require('source_metadata' not in sample, '该来源元数据仅用于身体测量样本')
                stamp = str(stamp)
                source = None
            end_at = sample.get("end_at")
            if sample_type == "active_energy" and end_at is not None:
                try:
                    start_time = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    end_time = datetime.fromisoformat(str(end_at).replace("Z", "+00:00"))
                    require(start_time.tzinfo is not None and end_time.tzinfo is not None,
                            "活动样本时间必须包含时区")
                    start_time = start_time.astimezone(timezone.utc)
                    end_time = end_time.astimezone(timezone.utc)
                except ValueError:
                    raise ApiError("VALIDATION_ERROR", "活动样本时间格式无效")
                local_start = start_time.astimezone(local_zone)
                next_midnight = datetime.combine(date.fromisoformat(day) + timedelta(days=1),
                                                 datetime.min.time(), local_zone).astimezone(timezone.utc)
                require(local_start.date().isoformat() == day and start_time < end_time <= next_midnight and
                        (end_time - start_time).total_seconds() <= 86400,
                        "活动样本必须按用户时区拆分到单一自然日")
                stamp = start_time.isoformat()
                end_at = end_time.isoformat()
            elif end_at is not None:
                # Non-energy samples are point values; an interval here would be misleading.
                raise ApiError("VALIDATION_ERROR", "该设备样本类型不支持时间区间")
            staged = stage_active and sample_type == "active_energy" and end_at is not None
            marker = batch_id if staged else None
            sample_id = new_id() if existing is None else existing['id']
            old_source = json.loads(existing['source_metadata_json']) if existing and existing['source_metadata_json'] is not None else None
            if existing is None:
                db.execute("""INSERT INTO device_samples(id,connection_id,external_id,
                    sample_type,start_at,end_at,local_date,value,unit,pending_activation,
                    import_batch_id,source_metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (sample_id, connection_id, external_id, sample_type, stamp,
                     end_at, day, value, SAMPLE_UNITS[sample_type], 1 if staged else 0, marker,
                     as_json(source) if source is not None else None))
                imported += 1
                affected_days.add(day)
                changed_external_ids.add(external_id)
            elif (float(existing["value"]) != value or existing["local_date"] != day or
                  existing["start_at"] != stamp or existing["end_at"] != end_at or
                  existing["sample_type"] != sample_type or old_source != source):
                db.execute("""UPDATE device_samples SET value=?,local_date=?,start_at=?,end_at=?,
                    sample_type=?,unit=?,pending_activation=?,import_batch_id=?,source_metadata_json=? WHERE id=?""",
                    (value, day, stamp, end_at, sample_type, SAMPLE_UNITS[sample_type],
                     (0 if existing["pending_activation"] == 0 else 1) if staged else 0,
                     marker, as_json(source) if source is not None else None, existing["id"]))
                updated += 1
                affected_days.update((day, existing["local_date"]))
                changed_external_ids.add(external_id)
            else:
                duplicate += 1
                if staged and (existing["import_batch_id"] != marker or existing["pending_activation"] == 2):
                    db.execute("""UPDATE device_samples SET import_batch_id=?,
                        pending_activation=CASE WHEN pending_activation=2 THEN 1 ELSE pending_activation END
                        WHERE id=?""", (marker, existing["id"]))
                    affected_days.add(day)
                    changed_external_ids.add(external_id)
            if sample_type in ('body_weight', 'body_fat'):
                body_history.record(db, sample_id, {'external_id': external_id, 'sample_type': sample_type,
                    'start_at': stamp, 'end_at': end_at, 'local_date': day, 'value': value,
                    'unit': SAMPLE_UNITS[sample_type], 'source_metadata': source}, metadata_supplied='source_metadata' in sample)
        if page is not None:
            for external_id in body_sync.missing(db, connection_id, page):
                old = db.execute('SELECT id,local_date FROM device_samples WHERE connection_id=? AND external_id=?',
                                 (connection_id, external_id)).fetchone()
                affected_days.add(old['local_date'])
                changed_external_ids.add(external_id)
                db.execute('UPDATE device_samples SET sync_excluded=1 WHERE id=?', (old['id'],))
                unseen += 1
        for active_day in activate_dates:
            changed_external_ids.update(row[0] for row in db.execute(
                "SELECT external_id FROM device_samples WHERE connection_id=? AND local_date=?",
                (connection_id, active_day)))
            db.execute("""UPDATE device_samples SET pending_activation=2 WHERE connection_id=?
                AND sample_type='active_energy' AND local_date=?
                AND (end_at IS NULL OR COALESCE(import_batch_id,'')!=?)
                AND pending_activation!=2""", (connection_id, active_day, batch_id))
            db.execute("""UPDATE device_samples SET pending_activation=0 WHERE connection_id=?
                AND sample_type='active_energy' AND local_date=? AND end_at IS NOT NULL
                AND import_batch_id=? AND pending_activation!=0""",
                (connection_id, active_day, batch_id))
            affected_days.add(active_day)
        affected_days.update(related_days(db, current_user_id(), connection["provider"], changed_external_ids))
        for affected_day in affected_days:
            db.execute("DELETE FROM daily_energy_snapshots WHERE user_id=? AND local_date=?",
                       (current_user_id(), affected_day))
            refresh_day(db, affected_day)
        if page is None:
            db.execute("UPDATE device_connections SET sync_cursor=?,last_synced_at=? WHERE id=?",
                       (data.get("sync_cursor"), utc_now(), connection_id))
        else:
            db.execute('UPDATE device_connections SET last_synced_at=? WHERE id=?', (utc_now(), connection_id))
        db.execute("INSERT INTO outbox_events(id,event_type,aggregate_id,payload_json) VALUES (?,?,?,?)",
                   (new_id(), "DeviceSamplesImported", connection_id, as_json({"count": imported, "updated": updated})))
        provenance.record_changes(db, before, _profile_state(db),
            ('device.' + connection_id + '.' + key for key in provenance.CONNECTION_FIELDS), 'device')
        if imported or updated or deleted or unseen or restored or any(sample.get('sample_type') in ('body_weight', 'body_fat') for sample in samples):
            _calibrate_body_measurements(db, connection_id)
        if deleted or unseen or restored:
            from app.application.profile.service import _refresh_target_if_ready
            _refresh_target_if_ready(db)
        if page is not None:
            pending = db.execute("SELECT COUNT(*) FROM sync_conflicts WHERE user_id=? AND reason='TIME_OVERLAP' AND resolution IS NULL", (current_user_id(),)).fetchone()[0]
            result = {'imported': imported, 'updated': updated, 'duplicates': duplicate, 'deleted': deleted,
                      'obsolete': obsolete, 'unseen': unseen, 'restored': restored, 'pending_conflicts': pending}
            body_sync.finish(db, connection_id, page, result)
            return result
    with connect() as db:
        pending = db.execute("""SELECT COUNT(*) FROM sync_conflicts WHERE user_id=?
            AND reason='TIME_OVERLAP' AND resolution IS NULL""", (current_user_id(),)).fetchone()[0]
    return {"imported": imported, "updated": updated, "duplicates": duplicate,
            "pending_conflicts": int(pending)}


def _calibrate_body_measurements(db, connection_id: str) -> None:
    changed = False
    provider = db.execute('SELECT provider FROM device_connections WHERE id=?', (connection_id,)).fetchone()['provider']
    weights = db.execute("""SELECT * FROM device_samples WHERE connection_id=? AND sample_type='body_weight'
        AND sync_excluded=0 ORDER BY start_at""", (connection_id,)).fetchall()
    for weight in weights:
        if not 25 <= float(weight['value']) <= 350:
            continue
        weight_source = json.loads(weight['source_metadata_json']) if weight['source_metadata_json'] is not None else None
        weight_app = weight_source['app_id'] if weight_source else None
        fat = db.execute("""SELECT id,value,start_at,source_metadata_json FROM device_samples WHERE connection_id=? AND sample_type='body_fat'
            AND local_date=? AND sync_excluded=0 AND value BETWEEN 0 AND 100 AND measurement_time_key(start_at) IS NOT NULL
            AND ((? IS NULL AND json_extract(source_metadata_json,'$.app_id') IS NULL)
                OR json_extract(source_metadata_json,'$.app_id')=?)
            ORDER BY measurement_time_key(start_at) DESC,rowid DESC LIMIT 1""",
            (connection_id, weight['local_date'], weight_app, weight_app)).fetchone()
        fat_value = float(fat['value']) if fat else None
        weight_version = db.execute('SELECT id FROM device_body_sample_versions WHERE sample_id=? ORDER BY revision DESC LIMIT 1',
                                    (weight['id'],)).fetchone()[0]
        fat_version = db.execute('SELECT id FROM device_body_sample_versions WHERE sample_id=? ORDER BY revision DESC LIMIT 1',
                                 (fat['id'],)).fetchone()[0] if fat else None
        existing = db.execute('SELECT * FROM body_measurement_heads WHERE user_id=? AND device_sample_id=?',
                              (current_user_id(), weight['id'])).fetchone()
        sources = {'weight_kg': dict(weight), 'measured_at': dict(weight), 'body_fat_pct': dict(fat) if fat else None}
        if existing is None or (float(existing['weight_kg']) != float(weight['value']) or existing['body_fat_pct'] != fat_value
                or existing['measured_at'] != weight['start_at'] or existing['weight_source_version_id'] != weight_version
                or existing['fat_source_version_id'] != fat_version):
            ident = new_id()
            db.execute('''INSERT INTO body_measurements(id,user_id,measured_at,weight_kg,body_fat_pct,
                source_type,device_sample_id,created_at,source_revision,replaces_measurement_id,
                weight_source_version_id,fat_source_version_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                (ident, current_user_id(), weight['start_at'], float(weight['value']), fat_value, provider, weight['id'], utc_now(),
                 existing['source_revision'] + 1 if existing else 0, existing['id'] if existing else None,
                 weight_version, fat_version))
            provenance.record_measurement(db, ident, None, 'device', sources)
            changed = True
        else:
            changed = provenance.record_measurement(db, existing['id'], dict(existing), 'device', sources) or changed
    if changed:
        from app.application.profile.service import _refresh_target_if_ready
        _refresh_target_if_ready(db)


def disconnect(connection_id: str, delete_history: bool = False) -> dict:
    require(type(delete_history) is bool, "设备历史处理选项无效")
    removed_samples = removed_measurements = removed_targets = removed_reports = 0
    with transaction() as db:
        from app.application.profile.service import _profile_state
        before = _profile_state(db)
        connection = db.execute("SELECT id,status,provider FROM device_connections WHERE id=? AND user_id=?",
                                (connection_id, current_user_id())).fetchone()
        if connection is None:
            raise ApiError("NOT_FOUND", "设备连接不存在", 404)
        if connection['provider'] == 'health_connect' and connection['status'] != 'REVOKED':
            db.execute("""UPDATE device_body_sync_states SET revision=revision+1,generation=generation+1,cursor_json=NULL,
                status='NOT_STARTED',pages=0,last_page_at=NULL WHERE connection_id=?""", (connection_id,))
            db.execute('DELETE FROM device_body_sync_seen WHERE connection_id=?', (connection_id,))
        source_ids = {row[0] for row in db.execute(
            "SELECT external_id FROM device_samples WHERE connection_id=?", (connection_id,))}
        days = related_days(db, current_user_id(), connection["provider"], source_ids)
        if delete_history:
            targets_before = db.execute('SELECT COUNT(*) FROM nutrition_targets WHERE user_id=?', (current_user_id(),)).fetchone()[0]
            sample_ids = "SELECT id FROM device_samples WHERE connection_id=?"
            measurement_ids = ("SELECT id FROM body_measurements WHERE user_id=? AND "
                               f"device_sample_id IN ({sample_ids})")
            removed_reports = db.execute("DELETE FROM diagnostic_reports WHERE user_id=?",
                                         (current_user_id(),)).rowcount
            db.execute(f"DELETE FROM sync_conflicts WHERE user_id=? AND sample_id IN ({sample_ids})",
                       (current_user_id(), connection_id))
            removed_targets = db.execute(
                f"DELETE FROM nutrition_targets WHERE user_id=? AND measurement_id IN ({measurement_ids})",
                (current_user_id(), current_user_id(), connection_id)).rowcount
            removed_measurements = db.execute(
                f"DELETE FROM body_measurements WHERE id IN ({measurement_ids})",
                (current_user_id(), connection_id)).rowcount
            removed_samples = db.execute("DELETE FROM device_samples WHERE connection_id=?",
                                         (connection_id,)).rowcount
            removed_targets = targets_before - db.execute('SELECT COUNT(*) FROM nutrition_targets WHERE user_id=?', (current_user_id(),)).fetchone()[0]
        db.execute("""UPDATE device_connections SET status='REVOKED',token_ref=NULL,
            sync_cursor=NULL,scopes_json='[]' WHERE id=?""", (connection_id,))
        if delete_history:
            db.execute('DELETE FROM profile_field_events WHERE user_id=? AND connection_id=?', (current_user_id(), connection_id))
        provenance.record_changes(db, None if delete_history else before, _profile_state(db),
            ('device.' + connection_id + '.' + key for key in provenance.CONNECTION_FIELDS), 'manual')
        for day in days:
            db.execute("DELETE FROM daily_energy_snapshots WHERE user_id=? AND local_date=?",
                       (current_user_id(), day))
            refresh_day(db, day)
    target_recalculated = False
    if removed_measurements:
        from app.application.profile.service import _refresh_target_if_ready, get_profile
        with transaction() as db:
            _refresh_target_if_ready(db)
        target_recalculated = get_profile()["target"] is not None
    return {"id": connection_id, "status": "REVOKED", "history_retained": not delete_history,
            "removed_samples": removed_samples, "removed_measurements": removed_measurements,
            "removed_targets": removed_targets, "removed_diagnostics": removed_reports,
            "target_recalculated": target_recalculated}
