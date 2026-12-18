"""Map the proposed DW contract to the miniapp's existing data model."""

import json
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from . import crew
from .db import atomic, encode, save_setting, setting
from .vinolog import UpstreamError

PREFIX = '/integrations/api/v1/miniapp'
SAMPLE_PEOPLE = {
    'worker': (5012, 'Алексей Соколов', '+70000005012'),
    'foreman': (4120, 'Мария Кузнецова', '+70000004120'),
    'chief': (4301, 'Иван Таранюк', '+70000004301'),
}


class LocalDW:
    def __init__(self, base, token):
        url = urlsplit(base)
        if (url.scheme, url.hostname) != ('http', '127.0.0.1') or not url.port or (
            url.path not in ('', '/') or url.query or url.fragment or url.username
        ):
            raise ValueError('MINIAPP_DW_MOCK_URL должен указывать на HTTP-сервис 127.0.0.1')
        if not token:
            raise ValueError('Укажите MINIAPP_DW_MOCK_TOKEN')
        self.url = base.rstrip('/') + PREFIX
        self.token = token
        self.lock = Lock()
        self.http = build_opener(ProxyHandler({}))

    def request(self, method, path, body=None, key=None):
        headers = {'Authorization': self.token, 'Accept': 'application/json'}
        if key:
            headers['Idempotency-Key'] = key
        data = None
        if body is not None:
            data = encode(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            request = Request(self.url + path, data=data, headers=headers, method=method)
            with self.http.open(request, timeout=4) as response:
                return json.loads(response.read(3_000_000))
        except HTTPError as error:
            try:
                code = json.loads(error.read(8192))['error']['code']
            except (OSError, ValueError, KeyError, TypeError):
                code = ''
            message = {
                'identity_conflict': 'Данные регистрации в DW относятся к разным аккаунтам',
                'identity_verification_required': 'DW требует подтвердить существующий аккаунт',
            }.get(code, 'Имитатор DW временно не вернул данные')
            raise UpstreamError(message) from None
        except (ValueError, OSError):
            raise UpstreamError('Имитатор DW недоступен. Повторите позже') from None

    @staticmethod
    def shift_path(day):
        return '/shifts/shift-' + day

    def register(self, profile, key):
        messenger = profile['messenger']
        field = 'max_id' if messenger['platform'] == 'max' else 'tg_id'
        result = self.request('POST', '/users/register', {
            'full_name': profile['full_name'],
            'phone_number': profile['phone'],
            field: messenger['id'],
        }, key)
        return {'id': str(result['user_id']), 'email': result.get('email'), 'password': result.get('password')}

    def assignments(self, day):
        rows = self.request('GET', self.shift_path(day)+'/assignments')['assignments']
        return [{'person_id': str(row['user_id']), 'order_number': row['order_number'],
                 'cell': row['cell']['name'] if row['cell'] else None, 'clicker_id': row['clicker_id']}
                for row in rows]

    def timesheet(self, day):
        result = self.request('GET', '/work_reports/day?' + urlencode({'date': day}))
        rows = []
        for worker in result['workers']:
            cells = sorted({order['cell']['name'] for order in worker['work_orders'] if order['cell']})
            rows.append({'person_id': str(worker['user_id']), 'full_name': worker['full_name'],
                         'hectares': worker['totals']['hectares'], 'amount': worker['totals']['amount'],
                         'cell': ', '.join(cells) or None})
        return {'complete': result['complete'], 'rows': rows}

    def sync_shift(self, db, day):
        """Persist the exact outgoing snapshot before sending so a retry reuses its revision."""
        key = 'local-dw-shift:' + day
        with self.lock:
            with atomic(db):
                shift = db.execute(
                    "SELECT s.state,p.vinolog_id FROM shifts s LEFT JOIN profiles p ON p.id=s.foreman_id "
                    "WHERE s.day=? AND s.state IN ('open','closed')", (day,)).fetchone()
                if not shift:
                    return None
                open_day = shift['state'] == 'open'
                payload = {
                    'date': day,
                    'status': shift['state'],
                    'foreman_user_id': int(shift['vinolog_id']) if open_day and shift['vinolog_id'] else None,
                    'participants': sorted(({'user_id': int(p['vinolog_id'])} for p in crew.roster(db, day)),
                                           key=lambda p: p['user_id']) if open_day else [],
                }
                last = json.loads(setting(db, key, '{}'))
                previous = last.get('payload', {})
                if previous and all(previous.get(field) == value for field, value in payload.items()):
                    if last.get('result') is not None:
                        return last['result']
                    payload = previous
                else:
                    payload['revision'] = previous.get('revision', 0) + 1
                    save_setting(db, key, encode({'payload': payload}))
            result = self.request('PUT', self.shift_path(day), payload)
            save_setting(db, key, encode({'payload': payload, 'result': result}))
            return result
