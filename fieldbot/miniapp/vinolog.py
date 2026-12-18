"""Integration boundary. The HTTP field contract can be mapped to Vinolog once supplied."""
import json
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

class UpstreamError(RuntimeError):
    pass

class Vinolog:
    def __init__(self, base, token, registry, assignments, timesheet):
        self.base = base.rstrip('/')
        self.token = token
        self.paths = {'register': registry, 'assignments': assignments, 'timesheet': timesheet}
    def call(self, operation, *, day=None, payload=None, key=None):
        path = self.paths[operation]
        if not self.base.startswith('https://') or not path.startswith('/') or path.startswith('//') or not self.token:
            raise UpstreamError('Для Винолога ещё не настроено подключение')
        url = self.base + path
        if day:
            url += ('&' if '?' in url else '?') + urlencode({'date': day})
        headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json'}
        if key:
            headers['Idempotency-Key'] = key
        if payload is not None:
            headers['Content-Type'] = 'application/json'
        try:
            req = Request(url, json.dumps(payload).encode() if payload is not None else None, headers)
            with urlopen(req, timeout=12) as result:
                data = json.loads(result.read(3_000_000))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, OSError):
            raise UpstreamError('Винолог пока не вернул данные. Повторите позже') from None
    def register(self, profile, key):
        data = self.call('register', payload=profile, key=key)
        fields = {}
        for field in ('id', 'email', 'password'):
            value = data.get(field)
            if value is None or not isinstance(value, (str, int)) or not str(value).strip() or len(str(value)) > 250:
                raise UpstreamError('Ответ регистрации Винолога неполный')
            fields[field] = str(value)
        return fields
    def assignments(self, day):
        rows = self.call('assignments', day=day).get('rows')
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not row.get('person_id')
            or any(row.get(key) is not None and not isinstance(row[key], str)
                   for key in ('order_number','cell','clicker_id'))
            for row in rows
        ):
            raise UpstreamError('Винолог вернул некорректный список назначений')
        return rows
    def timesheet(self, day):
        return self.call('timesheet', day=day)

class DemoVinolog:
    def register(self, profile, key):
        suffix = key[:10]
        return {'id': 'demo-'+suffix, 'email': f'crew-{suffix}@example.test',
                'password': 'demo-'+suffix}
    def assignments(self, day):
        return [
            {'person_id':'demo-worker', 'order_number':'И1711Н5', 'cell':'12Б', 'clicker_id':'5607788'},
            {'person_id':'demo-worker', 'order_number':'И1711Н6', 'cell':'12В', 'clicker_id':'5607788'},
            {'person_id':'demo-foreman', 'order_number':'И1711Н7', 'cell':'14А', 'clicker_id':'5667600'},
        ]
    def timesheet(self, day):
        return {'complete': True, 'rows': [
            {'person_id':'demo-worker','full_name':'Алексей Соколов','hectares':'1.42','amount':'4402','cell':'12Б'},
            {'person_id':'demo-worker','full_name':'Алексей Соколов','hectares':'0.83','amount':'2573','cell':'12В'},
            {'person_id':'demo-foreman','full_name':'Мария Кузнецова','hectares':'1.80','amount':'5580','cell':'14А'}]}
