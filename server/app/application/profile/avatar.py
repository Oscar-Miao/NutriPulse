"""One current local avatar, independently versioned and never sent to an Agent."""
import base64
import binascii
import hashlib
import io
import re

from PIL import Image

from app.infrastructure.agent.sharing import POLICY_LOCK
from app.infrastructure.db.database import connect, transaction
from app.infrastructure.files.image_upload import clean_upload_image
from app.shared.errors import ApiError, require
from app.shared.resource_version import expected_version, resource_version
from app.shared.util import current_user_id, as_json, utc_now


def metadata(db) -> dict:
    row = dict(db.execute('''SELECT image_sha256,mime_type,width,height,revision,updated_at
        FROM profile_avatars WHERE user_id=?''', (current_user_id(),)).fetchone())
    row['version'] = resource_version(db, row.pop('revision'))
    row['has_image'] = row['image_sha256'] is not None
    return row


def _current(db) -> dict:
    return metadata(db) | {'image_base64': db.execute(
        'SELECT image_base64 FROM profile_avatars WHERE user_id=?', (current_user_id(),)).fetchone()[0]}


def get() -> dict:
    with connect() as db:
        db.execute('BEGIN')
        return _current(db)


def update(data: dict, request_key: str | None) -> dict:
    version = expected_version(data)
    require(data.keys() <= {'version', 'image_base64', 'mime_type'} and 'image_base64' in data,
            '头像请求须明确提供图片或移除操作')
    require(isinstance(request_key, str) and re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', request_key) is not None,
            '请提交本次头像操作的有效请求键')
    encoded, mime = data['image_base64'], data.get('mime_type')
    if encoded is None:
        require(mime is None, '移除头像时图片类型须留空')
        digest, width, height = None, None, None
    else:
        require(isinstance(encoded, str) and 1 <= len(encoded) <= 4_700_000, '头像图片内容无效或超过上传限制')
        require(mime in ('image/jpeg', 'image/png', 'image/webp'), '头像仅支持 JPEG、PNG 或 WebP')
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ApiError('VALIDATION_ERROR', '头像 Base64 内容无效') from error
        require(0 < len(raw) <= 3_500_000, '头像图片须在 3.5 MB 以内')
        image = clean_upload_image(raw, mime, output_dimension=512)
        digest = hashlib.sha256(image).hexdigest()
        with Image.open(io.BytesIO(image)) as normalized:
            width, height = normalized.size
        encoded, mime = base64.b64encode(image).decode('ascii'), 'image/jpeg'
    input_hash = hashlib.sha256(as_json({'version': version, 'image_sha256': digest}).encode()).hexdigest()
    with POLICY_LOCK, transaction() as db:
        row = db.execute('SELECT revision,image_sha256 FROM profile_avatars WHERE user_id=?', (current_user_id(),)).fetchone()
        current_version = resource_version(db, row['revision'])
        if version.split(':')[0] != current_version.split(':')[0]:
            raise ApiError('VERSION_CONFLICT', '个人数据或隐私设置已变化，请重新读取头像', 409)
        prior = db.execute('''SELECT input_hash,applied_revision FROM avatar_update_requests
            WHERE user_id=? AND request_key=?''', (current_user_id(), request_key)).fetchone()
        if prior is not None:
            if prior['input_hash'] != input_hash:
                raise ApiError('VERSION_CONFLICT', '同一头像请求键不能用于不同内容或版本', 409)
            revision = prior['applied_revision']
        else:
            if version != current_version:
                raise ApiError('VERSION_CONFLICT', '头像已在其他位置变化，请核对当前头像后再决定是否替换', 409)
            revision = row['revision']
            if digest != row['image_sha256']:
                from app.application.profile import provenance
                from app.application.profile.service import _profile_state
                before = _profile_state(db)
                revision += 1
                db.execute('''UPDATE profile_avatars SET image_base64=?,image_sha256=?,mime_type=?,width=?,height=?,
                    revision=?,updated_at=? WHERE user_id=?''', (encoded, digest, mime, width, height, revision, utc_now(), current_user_id()))
                provenance.record_changes(db, before, _profile_state(db), ('avatar.image_sha256',), 'manual')
            db.execute('''INSERT INTO avatar_update_requests(user_id,request_key,input_hash,applied_revision,completed_at)
                VALUES (?,?,?,?,?)''', (current_user_id(), request_key, input_hash, revision, utc_now()))
        current = _current(db)
        return {'applied_revision': revision, 'current': current,
                'superseded': current['version'] != resource_version(db, revision)}
