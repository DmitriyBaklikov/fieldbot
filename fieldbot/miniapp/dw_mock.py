"""Loopback-only test server for the proposed Winery ERP API."""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal
import hmac
import json
import os
import re
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..store import now
from .db import atomic, connect, encode, save_setting, setting
from .dw_contract import PREFIX, SAMPLE_PEOPLE

Stage = Literal['pending', 'partial', 'complete', 'unavailable']
USER_ID = Annotated[int, Field(gt=0, strict=True)]


class Registration(BaseModel):
    full_name: str = Field(min_length=3, max_length=120)
    phone_number: str = Field(max_length=35)
    tg_id: str | None = Field(default=None, max_length=120)
    max_id: str | None = Field(default=None, max_length=120)


class Participant(BaseModel):
    user_id: USER_ID


class Shift(BaseModel):
    date: date
    revision: int = Field(ge=1, strict=True)
    status: Literal['open', 'closed']
    foreman_user_id: USER_ID | None
    participants: list[Participant] = Field(max_length=500)


class Scenario(BaseModel):
    stage: Stage = 'partial'
    user_ids: list[USER_ID] = Field(default_factory=list, max_length=500)
    without_assignments: bool = False
    shift_locked: bool = False


@contextmanager
def database(path):
    db = connect(path)
    try:
        yield db
    finally:
        db.close()


def fail(status, code, message):
    raise HTTPException(status, {'code': code, 'message': message})


def normalize_phone(raw):
    digits = re.sub(r'[\s()-]', '', raw)
    if not re.fullmatch(r'\+?[0-9]{10,15}', digits):
        fail(422, 'validation_failed', 'Некорректный номер телефона')
    if digits.startswith('+'):
        return digits
    return '+7'+digits[1:] if len(digits)==11 and digits.startswith('8') else '+'+digits


def get_shift(db, external_id):
    row = db.execute('SELECT * FROM dw_shifts WHERE external_id=?', (external_id,)).fetchone()
    if not row:
        fail(404, 'not_found', 'Смена не найдена')
    return row


def valid_user(db, user_id):
    return db.execute('SELECT 1 FROM dw_users WHERE user_id=?', (user_id,)).fetchone() is not None


def identifiers(result):
    return {p['user_id'] for p in result['participants'] if p['status']=='found'}


def scenario_for(db, day):
    saved = setting(db, 'scenario:'+str(day))
    if saved:
        return Scenario.model_validate_json(saved)
    stage = 'complete' if day < now().date() else 'partial' if day == now().date() else 'pending'
    return Scenario(stage=stage)


def assignments_for(day, people):
    rows = []
    for user_id in sorted(set(people)):
        order_offset = {5012: 0, 4120: 2, 4301: 3}.get(user_id, user_id+5)
        cell_number = {5012: 12, 4120: 14, 4301: 15}.get(user_id, 16+user_id%20)
        for slot in range(2 if user_id == 5012 else 1):
            order_index = order_offset+slot
            rows.append({
                'user_id': user_id,
                'work_order_id': day.toordinal()*1_000_000+order_index+1,
                'order_number': f'И{day:%d%m}Н{5+order_index}',
                'cell': {'id': cell_number*2+64+slot, 'name': f'{cell_number}{("Б","В")[slot]}'},
                'clicker_id': '5607788' if user_id==5012 else str(5600000+user_id),
            })
    return rows


def create_app(path=None, token=None):
    if path is None:
        path = os.environ.get('MINIAPP_DW_MOCK_DB', 'var/dw-mock.sqlite3')
    if token is None:
        token = os.environ['MINIAPP_DW_MOCK_TOKEN']
    if not token:
        raise ValueError('Укажите MINIAPP_DW_MOCK_TOKEN')
    with database(path) as db:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dw_users(
          user_id INTEGER PRIMARY KEY, full_name TEXT NOT NULL, phone TEXT NOT NULL UNIQUE,
          tg_id TEXT UNIQUE, max_id TEXT UNIQUE
        );
        CREATE TABLE IF NOT EXISTS dw_registrations(key TEXT PRIMARY KEY, payload TEXT NOT NULL, result TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dw_shifts(
          external_id TEXT PRIMARY KEY, date TEXT NOT NULL, revision INTEGER NOT NULL,
          payload TEXT NOT NULL, result TEXT NOT NULL, worked TEXT NOT NULL
        );
        """)
        if os.environ.get('MINIAPP_DW_MOCK_SEED', '1')=='1':
            with atomic(db):
                for person in SAMPLE_PEOPLE.values():
                    db.execute('INSERT OR IGNORE INTO dw_users(user_id,full_name,phone) VALUES(?,?,?)', person)

    app = FastAPI(title='Локальный имитатор DW-10271', version='1.1')
    def require_token(authorization: str = Header(default='')):
        if not hmac.compare_digest(authorization.encode(), token.encode()):
            fail(401, 'unauthorized', 'Нужен токен интеграции')

    api = APIRouter(prefix=PREFIX, dependencies=[Depends(require_token)])
    lab = APIRouter(prefix='/lab')

    @app.middleware('http')
    async def local_only(request: Request, call_next):
        if request.client.host not in ('127.0.0.1', '::1'):
            return JSONResponse({'error': {'code': 'forbidden', 'message': 'Доступен только локально'}}, status_code=403)
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(HTTPException)
    async def api_error(request, error):
        return JSONResponse({'error': error.detail}, status_code=error.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation(request, error):
        field = '.'.join(map(str, error.errors()[0]['loc']))
        return JSONResponse({'error': {'code': 'validation_failed', 'message': 'Проверьте поля запроса',
                                      'details': {'field': field}}}, status_code=422)

    @app.get('/health')
    def health():
        return {'status': 'ok', 'service': 'dw-mock'}

    @api.post('/users/register')
    def register(person: Registration, idempotency_key: str = Header(min_length=1, max_length=160)):
        phone = normalize_phone(person.phone_number)
        body = encode(person.model_dump())
        if not (person.tg_id or person.max_id):
            fail(422, 'validation_failed', 'Нужен ID мессенджера')
        with database(path) as db, atomic(db):
            prior = db.execute('SELECT * FROM dw_registrations WHERE key=?', (idempotency_key,)).fetchone()
            if prior:
                if prior['payload'] != body:
                    fail(422, 'idempotency_payload_mismatch', 'Ключ уже использован для другого запроса')
                return json.loads(prior['result'])
            identities = db.execute('SELECT * FROM dw_users WHERE phone=? OR tg_id=? OR max_id=?',
                                    (phone, person.tg_id, person.max_id)).fetchall()
            if len(identities)>1:
                fail(409, 'identity_conflict', 'Телефон и мессенджер принадлежат разным аккаунтам')
            if identities:
                existing = identities[0]
                pairs = [(existing[field], getattr(person, field)) for field in ('tg_id', 'max_id')]
                if any(old and new and old != new for old, new in pairs):
                    fail(409, 'identity_conflict', 'У аккаунта указан другой мессенджер')
                if not any(old and old == new for old, new in pairs):
                    fail(409, 'identity_verification_required', 'Нужно подтвердить существующий аккаунт')
                changed = any(new and not old for old, new in pairs)
                if changed:
                    db.execute('UPDATE dw_users SET tg_id=coalesce(tg_id,?),max_id=coalesce(max_id,?) WHERE user_id=?',
                               (person.tg_id, person.max_id, existing['user_id']))
                result = {'status': 'updated' if changed else 'found', 'user_id': existing['user_id']}
            else:
                user_id = db.execute('INSERT INTO dw_users(full_name,phone,tg_id,max_id) VALUES(?,?,?,?)',
                                     (person.full_name, phone, person.tg_id, person.max_id)).lastrowid
                result = {'user_id': user_id, 'status': 'created', 'email': f'worker{user_id}@example.test',
                          'password': secrets.token_urlsafe(11)}
            db.execute('INSERT INTO dw_registrations VALUES(?,?,?)', (idempotency_key, body, encode(result)))
            return result

    @api.put('/shifts/{external_id}')
    def put_shift(external_id: str, shift: Shift):
        body = encode(shift.model_dump(mode='json'))
        people = [person.user_id for person in shift.participants]
        if len(external_id)>128 or len(people)!=len(set(people)) or (shift.status=='closed' and (people or shift.foreman_user_id)):
            fail(422, 'validation_failed', 'Проверьте состав смены')
        with database(path) as db, atomic(db):
            earlier = db.execute('SELECT * FROM dw_shifts WHERE external_id=?', (external_id,)).fetchone()
            present, worked = set(), set()
            if earlier:
                prior = json.loads(earlier['result'])
                if prior['status']=='cancelled':
                    fail(409, 'shift_cancelled', 'Смена окончательно отменена')
                if shift.revision < earlier['revision']:
                    fail(409, 'stale_revision', 'Принята более свежая версия смены')
                if shift.revision == earlier['revision']:
                    if body != earlier['payload']:
                        fail(422, 'revision_payload_mismatch', 'Версия уже принята с другим составом')
                    return prior
                if earlier['date'] != str(shift.date):
                    fail(422, 'validation_failed', 'Дата смены не может измениться')
                present, worked = identifiers(prior), set(json.loads(earlier['worked']))
                if shift.date <= now().date() and scenario_for(db, shift.date).stage in ('partial','complete'):
                    worked.update(present)
            if scenario_for(db, shift.date).shift_locked:
                fail(422, 'shift_date_closed', 'Отчётность за дату закрыта')
            if shift.foreman_user_id and not valid_user(db, shift.foreman_user_id):
                fail(422, 'validation_failed', 'Ответственный не найден')
            rows = []
            for user_id in people:
                if valid_user(db, user_id):
                    rows.append({'user_id': user_id, 'status': 'found'})
                else:
                    rows.append({'user_id': user_id, 'status': 'invalid',
                                 'error': {'code': 'worker_not_found', 'message': 'Работник не найден'}})
            rows.extend({'user_id': removed, 'status': 'removed', 'has_work_orders': removed in worked}
                        for removed in sorted(present-set(people)))
            result = {'external_id': external_id, 'date': str(shift.date), 'revision': shift.revision,
                      'status': shift.status, 'foreman_user_id': shift.foreman_user_id, 'participants': rows}
            db.execute('INSERT INTO dw_shifts VALUES(?,?,?,?,?,?) ON CONFLICT(external_id) DO UPDATE SET '
                       'revision=excluded.revision,payload=excluded.payload,result=excluded.result,worked=excluded.worked',
                       (external_id, str(shift.date), shift.revision, body, encode(result), encode(sorted(worked))))
            return result

    @api.get('/shifts/{external_id}')
    def read_shift(external_id: str):
        with database(path) as db:
            result = json.loads(get_shift(db, external_id)['result'])
            result['participants'] = [p for p in result['participants'] if p['status']!='removed']
            return result

    @api.delete('/shifts/{external_id}')
    def delete_shift(external_id: str):
        with database(path) as db, atomic(db):
            shift = get_shift(db, external_id)
            result = json.loads(shift['result'])
            day = date.fromisoformat(shift['date'])
            worked = set(json.loads(shift['worked']))
            if day<=now().date() and scenario_for(db,day).stage in ('partial','complete'):
                worked.update(identifiers(result))
            result.update(status='cancelled', foreman_user_id=None, participants=[])
            db.execute('UPDATE dw_shifts SET result=?,worked=? WHERE external_id=?',
                       (encode(result), encode(sorted(worked)), external_id))
            return {'external_id': external_id, 'status': 'cancelled'}

    @api.get('/shifts/{external_id}/assignments')
    def assignments(external_id: str):
        with database(path) as db:
            row = get_shift(db, external_id)
            day = date.fromisoformat(row['date'])
            scenario = scenario_for(db, day)
            if scenario.stage=='unavailable':
                fail(503, 'temporarily_unavailable', 'Тестовый сбой DW')
            people = identifiers(json.loads(row['result']))
            return {'external_id': external_id, 'date': row['date'], 'as_of': now().isoformat(),
                    'assignments': [] if scenario.without_assignments else assignments_for(day, people)}

    def work_report(db, day, *, shift_external_id=None, include_all=False, user_id=None):
        scenario = scenario_for(db, day)
        if scenario.stage=='unavailable':
            fail(503, 'temporarily_unavailable', 'Тестовый сбой DW')
        shifts = db.execute('SELECT * FROM dw_shifts WHERE date=?', (str(day),)).fetchall()
        if shift_external_id:
            shift = get_shift(db, shift_external_id)
            shifts = [shift] if shift['date']==str(day) else []
        people = set(scenario.user_ids) if not shift_external_id else set()
        for row in shifts:
            people.update(identifiers(json.loads(row['result'])))
            people.update(json.loads(row['worked']))
        complete = scenario.stage=='complete'
        work = {}
        if scenario.stage!='pending':
            for assigned in assignments_for(day, people):
                ident = assigned['user_id']
                if ident==5012:
                    amount = Decimal('1.42') if assigned['order_number'].endswith('Н5') else Decimal('0.83')
                else:
                    amount = Decimal('1.80') if ident==4120 else Decimal(f'1.{ident%100:02d}')
                if not complete:
                    amount -= Decimal('0.10')
                reached = int(amount*2000)
                data = {k: v for k,v in assigned.items() if k not in ('user_id','clicker_id')}
                data.update(status='completed' if complete else 'in_progress', confirmed=complete,
                            hectares=str(amount), bushes=reached, rows_done=[{'from': 1, 'to': reached//100}],
                            started_at=f'{day}T09:05:00+03:00', finished_at=f'{day}T16:40:00+03:00' if complete else None)
                work.setdefault(ident, []).append(data)
        included = {user_id} if user_id else set(work) if include_all and not shift_external_id else people
        workers = []
        for ident in sorted(included):
            person = db.execute('SELECT full_name FROM dw_users WHERE user_id=?', (ident,)).fetchone()
            orders = work.get(ident, [])
            ha = sum((Decimal(order['hectares']) for order in orders), Decimal('0.00'))
            workers.append({'user_id': ident, 'full_name': person['full_name'], 'work_orders': orders,
                            'totals': {'work_orders': len(orders), 'bushes': sum(o['bushes'] for o in orders),
                                       'hectares': str(ha) if orders or complete else None,
                                       'amount': str((ha*3100).quantize(Decimal('0.01'))) if complete else None}})
        totals = {'workers': len(workers),
                  'work_orders': len({order['work_order_id'] for w in workers for order in w['work_orders']}),
                  'bushes': sum(w['totals']['bushes'] for w in workers),
                  'hectares': str(sum((Decimal(w['totals']['hectares'] or '0') for w in workers), Decimal('0.00')))}
        return {'date': str(day), 'as_of': now().isoformat(), 'complete': complete, 'workers': workers, 'totals': totals}

    @api.get('/work_reports/day')
    def day_report(date: date, shift_external_id: str | None = None, include_all: bool = False):
        with database(path) as db:
            return work_report(db, date, shift_external_id=shift_external_id, include_all=include_all)

    @api.get('/work_reports/worker')
    def worker_report(date: date, user_id: int | None = None, phone_number: str | None = None,
                      tg_id: str | None = None, max_id: str | None = None):
        with database(path) as db:
            rows = db.execute('SELECT user_id FROM dw_users WHERE user_id=? OR phone=? OR tg_id=? OR max_id=?',
                              (user_id, normalize_phone(phone_number) if phone_number else None, tg_id, max_id)).fetchall()
            if len(rows)>1:
                fail(409, 'identity_conflict', 'Идентификаторы принадлежат разным работникам')
            if not rows:
                fail(404, 'worker_not_found', 'Работник не найден')
            report = work_report(db, date, user_id=rows[0]['user_id'])
            return {'date': report['date'], 'as_of': report['as_of'], 'complete': report['complete'],
                    'worker': report['workers'][0]}

    @lab.get('/users', summary='Список тестовых работников и их user_id')
    def users():
        with database(path) as db:
            return [dict(row) for row in db.execute('SELECT user_id,full_name FROM dw_users ORDER BY user_id')]

    @lab.get('/days/{day}', summary='Текущее состояние тестового дня')
    def read_scenario(day: date):
        with database(path) as db:
            return scenario_for(db, day)

    @lab.put('/days/{day}', summary='Изменить тестовые данные на дату')
    def change_scenario(day: date, scenario: Scenario):
        with database(path) as db:
            if any(not valid_user(db, ident) for ident in scenario.user_ids):
                fail(422, 'validation_failed', 'Укажите user_id из GET /lab/users')
            save_setting(db, 'scenario:'+str(day), scenario.model_dump_json())
        return scenario

    app.include_router(api)
    app.include_router(lab)
    return app
