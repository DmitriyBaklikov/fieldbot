import base64
import binascii
import hashlib
import hmac
import json
import secrets
from time import time
from urllib.parse import parse_qsl

from fastapi import HTTPException

PLATFORMS = {'telegram', 'max'}
ROLES = {'worker': 'Рабочий', 'foreman': 'Бригадир', 'chief': 'Главный бригадир'}

def platform_identity(platform, init_data, token, *, current=None):
    if platform not in PLATFORMS or not token or len(init_data) > 16000:
        raise HTTPException(401, 'Откройте миниапп из бота')
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True, max_num_fields=40)
        values = dict(pairs)
        if len(pairs) != len(values):
            raise ValueError
        supplied = values.pop('hash')
        now = time() if current is None else current
        if not -30 <= now - int(values['auth_date']) <= 600:
            raise ValueError
        data = '\n'.join(f'{key}={value}' for key, value in sorted(values.items()))
        key = hmac.digest(b'WebAppData', token.encode(), 'sha256')
        if not hmac.compare_digest(supplied, hmac.new(key, data.encode(), 'sha256').hexdigest()):
            raise ValueError
        identity = json.loads(values['user'])['id']
        if type(identity) is not int or identity < 1:
            raise ValueError
        return str(identity), values.get('start_param')
    except (ValueError, KeyError, TypeError):
        raise HTTPException(401, 'Подпись запуска недействительна. Заново откройте миниапп из бота') from None

class Sessions:
    def __init__(self, secret):
        self.key = hmac.digest(secret.encode(), b'field-miniapp-session-v1', 'sha256')

    def issue(self, platform, remote_id):
        body = base64.urlsafe_b64encode(json.dumps([platform, remote_id, int(time())]).encode()).decode()
        signature = hmac.new(self.key, body.encode(), 'sha256').hexdigest()
        return body+'.'+signature

    def read(self, token):
        try:
            if len(token)>1024:
                raise ValueError
            body, signature = token.split('.')
            if not hmac.compare_digest(signature, hmac.new(self.key, body.encode(), 'sha256').hexdigest()):
                raise ValueError
            platform, remote_id, issued = json.loads(base64.urlsafe_b64decode(body))
            if not 0 <= time()-issued <= 43200:
                raise ValueError
            return platform, remote_id
        except (ValueError,TypeError,binascii.Error):
            raise HTTPException(401, 'Войдите в миниапп заново') from None

def digest(code):
    return hashlib.sha256(code.encode()).hexdigest()

def issue_code(db, purpose, value):
    code = secrets.token_urlsafe(24)
    ttl = 600 if purpose == 'link' else 7 * 86400
    db.execute('INSERT INTO codes VALUES(?,?,?,?)', (digest(code), purpose, str(value), int(time()) + ttl))
    return code

def code_value(db, code, purpose):
    row = db.execute('SELECT value FROM codes WHERE digest=? AND purpose=? AND expiry>?',
                     (digest(code), purpose, int(time()))).fetchone()
    if not row:
        raise HTTPException(400, 'Ссылка недействительна или уже использована')
    return row['value']

def consume(db, code):
    db.execute('DELETE FROM codes WHERE digest=?', (digest(code),))
