from datetime import date, timedelta
from time import time
import hashlib
import json
import re

from fastapi import HTTPException

from ..store import now
from .auth import code_value, consume, digest
from .db import atomic, encode, setting, save_setting

CAPACITY = 10

def fail(status, message):
    raise HTTPException(status, message)

def current_week():
    today = now().date()
    return today - timedelta(days=today.weekday())

def shift_date(day, *, editable=False):
    try:
        value = date.fromisoformat(day)
    except ValueError:
        fail(400, 'Некорректная дата')
    if value.isoformat() != day:
        fail(400, 'Некорректная дата')
    if editable and not now().date() <= value <= current_week() + timedelta(days=13):
        fail(409, 'Дата вне периода планирования')
    return value

def account(db, platform, remote_id):
    return db.execute('SELECT * FROM accounts WHERE platform=? AND remote_id=?',
                      (platform, remote_id)).fetchone()

def profile(db, identity, roles=None):
    entry = account(db, *identity)
    row = None
    if entry and entry['profile_id']:
        row = db.execute('SELECT * FROM profiles WHERE id=?', (entry['profile_id'],)).fetchone()
    if not row or (roles is not None and row['role'] not in roles):
        fail(403, 'У аккаунта нет доступа к этому разделу')
    return row

def connect_account(db, identity, *, private=False):
    db.execute('INSERT INTO accounts(platform,remote_id,private_chat) VALUES(?,?,?) '
               'ON CONFLICT(platform,remote_id) DO UPDATE SET private_chat=max(private_chat,excluded.private_chat)',
               (*identity, int(private)))

def enqueue(db, key, identity, text, *, secret=False, report_day=None, report_view=None):
    db.execute('INSERT OR IGNORE INTO outbox(key,platform,remote_id,body,secret,report_day,report_view) '
               'VALUES(?,?,?,?,?,?,?)', (key, *identity, text, int(secret), report_day, report_view))

def destination(db, profile_id):
    return db.execute("SELECT platform,remote_id FROM accounts WHERE profile_id=? AND private_chat=1 "
                      "ORDER BY (platform='telegram') DESC, remote_id LIMIT 1", (profile_id,)).fetchone()

def notify(db, key, people, text):
    for profile_id in set(people):
        target = destination(db, profile_id)
        if target:
            enqueue(db, f'{key}:{profile_id}', tuple(target), text)

def members(db):
    return [r[0] for r in db.execute('SELECT id FROM profiles')]

def normalize_phone(phone):
    phone = re.sub(r'[\s()-]', '', phone)
    if not re.fullmatch(r'\+?[0-9]{10,15}', phone):
        fail(400, 'Введите номер телефона с кодом страны')
    digits = phone.lstrip('+')
    if len(digits)==11 and digits.startswith('8'):
        digits = '7'+digits[1:]
    elif len(digits)==10:
        digits = '7'+digits
    return '+'+digits


def register(db, vinolog, cipher, identity, full_name, phone, code, bootstrap):
    name = ' '.join(full_name.split())
    if not 3 <= len(name) <= 120 or len(name.split()) < 2 or not all(
        char.isalpha() or char in " -'’." for char in name
    ):
        fail(400, 'Укажите фамилию и имя')
    phone = normalize_phone(phone)
    with atomic(db):
        entry = account(db, *identity)
        if entry and entry['profile_id']:
            return entry['profile_id']
        if not entry or not entry['private_chat']:
            fail(409, 'Сначала нажмите «Запустить» в личном чате с ботом')
        reset = db.execute('SELECT profile_id FROM registration_resets WHERE platform=? AND remote_id=?',identity).fetchone()
        reserved_id = reset['profile_id'] if reset else None
        if any(row['id'] != reserved_id and normalize_phone(row['phone']) == phone
               for row in db.execute('SELECT id,phone FROM profiles')):
            fail(409, 'Профиль с этим телефоном уже существует. Выберите «Связать по номеру телефона»')
        if reserved_id is not None:
            if db.execute('SELECT 1 FROM accounts WHERE profile_id=?',(reserved_id,)).fetchone():
                fail(409, 'Сохранённый профиль уже привязан. Обратитесь к главному бригадиру')
            # Repeat onboarding for this exact messenger identity; retain the profile and DW bindings.
            db.execute('UPDATE profiles SET full_name=?,phone=? WHERE id=?',(name,phone,reserved_id))
            db.execute('UPDATE accounts SET profile_id=? WHERE platform=? AND remote_id=?',(reserved_id,*identity))
            db.execute('DELETE FROM registration_resets WHERE platform=? AND remote_id=?',identity)
            db.execute('DELETE FROM registration_claims WHERE platform=? AND remote_id=?',identity)
            return reserved_id
        uses_invite = bool(code) and identity not in bootstrap
        role = code_value(db, code, 'invite') if uses_invite else (
            'chief' if identity in bootstrap else 'worker'
        )
        key = hashlib.sha256(':'.join(identity).encode()).hexdigest()
        claim_key = digest(code) if uses_invite else 'direct:'+key
        db.execute('INSERT OR IGNORE INTO registration_claims VALUES(?,?,?)',(claim_key,*identity))
        claim = db.execute('SELECT platform,remote_id FROM registration_claims WHERE code_digest=?',
                           (claim_key,)).fetchone()
        if not claim or tuple(claim) != identity:
            fail(409, 'Регистрация уже начата. Продолжите с исходного аккаунта и ссылки')
    credentials = vinolog.register(
        {'full_name':name, 'phone':phone, 'role':role,
         'messenger':{'platform':identity[0], 'id':identity[1]}}, key)
    with atomic(db):
        entry = account(db, *identity)
        if entry['profile_id']:
            return entry['profile_id']
        if uses_invite:
            code_value(db, code, 'invite')
        existing = db.execute('SELECT id FROM profiles WHERE vinolog_id=?', (credentials['id'],)).fetchone()
        if existing:
            fail(409, 'Этот профиль уже существует. Привяжите второй аккаунт одноразовым кодом')
        profile_id = db.execute('INSERT INTO profiles(full_name,phone,role,vinolog_id) VALUES(?,?,?,?)',
                                (name,phone,role,credentials['id'])).lastrowid
        db.execute('UPDATE accounts SET profile_id=? WHERE platform=? AND remote_id=?', (profile_id,*identity))
        if uses_invite:
            consume(db, code)
        db.execute('DELETE FROM registration_claims WHERE code_digest=?',(claim_key,))
        return profile_id

def link(db, identity, code):
    with atomic(db):
        connect_account(db, identity)
        entry = account(db, *identity)
        if entry['profile_id']:
            fail(409, 'Аккаунт уже привязан')
        target = int(code_value(db, code, 'link'))
        if db.execute('SELECT 1 FROM accounts WHERE profile_id=? AND platform=?',(target,identity[0])).fetchone():
            fail(409, 'У сотрудника уже есть аккаунт этой платформы')
        db.execute('UPDATE accounts SET profile_id=? WHERE platform=? AND remote_id=?',(target,*identity))
        consume(db, code)

def set_day(db, day, state):
    shift_date(day, editable=True)
    with atomic(db):
        db.execute('INSERT OR IGNORE INTO shifts(day) VALUES(?)', (day,))
        old = db.execute('SELECT state FROM shifts WHERE day=?', (day,)).fetchone()[0]
        if old == state:
            return
        db.execute('UPDATE shifts SET state=? WHERE day=?', (state,day))
        stamp = now().isoformat()
        if state == 'open':
            message = 'Запись на смену открыта' if day > now().date().isoformat() else 'Рабочая смена подтверждена'
            notify(db, 'open:'+day+stamp, members(db), f'{message} · {day}.')
        else:
            affected = [row[0] for row in db.execute('SELECT profile_id FROM reservations WHERE day=?',(day,))]
            foreman = db.execute('SELECT foreman_id FROM shifts WHERE day=?',(day,)).fetchone()[0]
            if foreman:
                affected.append(foreman)
            db.execute('DELETE FROM reservations WHERE day=?',(day,))
            notify(db, 'closed:'+day+stamp, affected, f'Смена {day} отменена. Выберите другую дату в миниаппе.')

def assign_foreman(db, day, foreman_id):
    shift_date(day, editable=True)
    with atomic(db):
        shift = db.execute("SELECT foreman_id FROM shifts WHERE day=? AND state='open'", (day,)).fetchone()
        if not shift:
            fail(409, 'Сначала подтвердите рабочий день')
        if foreman_id is not None and not db.execute("SELECT 1 FROM profiles WHERE id=? AND role IN ('chief','foreman')",
                                                     (foreman_id,)).fetchone():
            fail(400, 'Выберите бригадира из списка')
        if shift[0] == foreman_id:
            return
        db.execute('UPDATE shifts SET foreman_id=? WHERE day=?',(foreman_id,day))
        stamp = now().isoformat()
        if shift[0]:
            notify(db,'foreman-removed:'+day+stamp,[shift[0]],f'Назначение бригадиром на {day} снято.')
        if foreman_id:
            notify(db,'foreman:'+day+stamp,[foreman_id],f'Вы назначены бригадиром на {day}.')

def roster_size(db, day):
    return db.execute("SELECT count(*) FROM reservations WHERE day=? AND state='booked'", (day,)).fetchone()[0]

def booking_cutoff_closed(db, day):
    stamp = now()
    return (day == (stamp.date()+timedelta(days=1)).isoformat() and stamp.hour >= 20
            and setting(db, 'booking-reopened:'+day) != '1')


def reopen_booking(db, day):
    shift_date(day, editable=True)
    with atomic(db):
        stamp = now()
        if day != (stamp.date()+timedelta(days=1)).isoformat() or stamp.hour < 20:
            fail(409, 'Повторное открытие доступно после 20:00 МСК для завтрашней смены')
        if not db.execute("SELECT 1 FROM shifts WHERE day=? AND state='open'", (day,)).fetchone():
            fail(409, 'Сначала подтвердите рабочий день')
        save_setting(db, 'booking-reopened:'+day, '1')


def check_booking_day(db, day):
    shift_date(day, editable=True)
    if day == now().date().isoformat():
        fail(409, 'Самостоятельная запись доступна на будущие смены')
    if not db.execute("SELECT 1 FROM shifts WHERE day=? AND state='open'", (day,)).fetchone():
        fail(409, 'Запись на эту дату закрыта')
    if booking_cutoff_closed(db, day):
        fail(409, 'Запись на завтра закрыта в 20:00 МСК. Открыть её может только главный бригадир')

def release(db, person, day):
    row = db.execute('SELECT state FROM reservations WHERE day=? AND profile_id=?',(day,person)).fetchone()
    if not row:
        fail(409, 'Запись на смену не найдена')
    db.execute('DELETE FROM reservations WHERE day=? AND profile_id=?',(day,person))
    db.execute("UPDATE outbox SET status='cancelled' WHERE key LIKE ? AND status='pending'",(f'confirm-shift:{day}:{person}:%',))
    if row['state'] == 'booked' and day > now().date().isoformat():
        queued = [r[0] for r in db.execute("SELECT profile_id FROM reservations WHERE day=? AND state='queued'",(day,))]
        notify(db,'vacancy:'+day+now().isoformat(),queued,
               f'На {day} освободилось место. Откройте миниапп и подтвердите запись.')

def book(db, person, day, *, move_from=None):
    with atomic(db):
        check_booking_day(db, day)
        previous = db.execute('SELECT state FROM reservations WHERE day=? AND profile_id=?',(day,person)).fetchone()
        if move_from is not None:
            shift_date(move_from, editable=True)
            if move_from == day:
                fail(400, 'Выберите другую дату')
            source = db.execute("SELECT 1 FROM reservations WHERE day=? AND profile_id=? AND state='booked'",
                                (move_from,person)).fetchone()
            if not source or previous and previous['state'] == 'booked':
                fail(409, 'Проверьте исходную запись и выберите свободную смену')
        if previous and previous['state'] == 'booked':
            return 'booked'
        full = roster_size(db, day) >= CAPACITY
        if full and move_from:
            fail(409, 'Новая смена заполнена. Ваша прежняя запись сохранена')
        state = 'queued' if full else 'booked'
        db.execute('INSERT INTO reservations VALUES(?,?,?,?) ON CONFLICT(day,profile_id) DO UPDATE SET state=excluded.state',
                   (day,person,state,int(time()*1000000)))
        if move_from:
            release(db, person, move_from)
            notify(db,'move:'+now().isoformat(),[person],f'Запись перенесена с {move_from} на {day}.')
        return state

def calendar(db, person):
    result = []
    start = current_week()
    for offset in range(14):
        day = (start+timedelta(days=offset)).isoformat()
        row = db.execute('SELECT s.*,p.full_name AS foreman FROM shifts s LEFT JOIN profiles p ON p.id=s.foreman_id '
                         'WHERE s.day=?', (day,)).fetchone()
        booking = db.execute('SELECT state FROM reservations WHERE day=? AND profile_id=?',(day,person['id'])).fetchone()
        details = db.execute('SELECT meeting_place,meeting_time,work_comment FROM shift_details WHERE day=?',(day,)).fetchone()
        result.append({'details':dict(details) if details else {},
                       'can_edit_details':day >= now().date().isoformat() and (person['role']=='chief' or (person['role']=='foreman' and row and row['foreman_id']==person['id'])),
                       'date':day, 'state':row['state'] if row else 'pending',
                       'past':day < now().date().isoformat(), 'bookable':day > now().date().isoformat() and not booking_cutoff_closed(db,day),
                       'booking_cutoff_closed':booking_cutoff_closed(db,day),
                       'count':roster_size(db,day), 'mine':booking[0] if booking else None,
                       'foreman_id':row['foreman_id'] if row and person['role']!='worker' else None,
                       'foreman':row['foreman'] if row and person['role']!='worker' else None,
                       'forecast':json.loads(row['forecast']) if row and row['forecast'] else None})
    return result

def roster(db, day):
    return db.execute("SELECT p.* FROM profiles p JOIN reservations r ON p.id=r.profile_id "
                      "WHERE r.day=? AND r.state='booked' ORDER BY p.full_name,p.id",(day,)).fetchall()

def sync_weather(db, fetch, interpret, *, at=None, demo=False):
    at = at or now()
    data = fetch()['hourly']
    lookup = {stamp:i for i,stamp in enumerate(data['time'])}
    monday = at.date()-timedelta(days=at.weekday())
    parsed = {}
    for offset in range(14):
        day = (monday+timedelta(days=offset)).isoformat()
        if day < at.date().isoformat():
            continue
        try:
            decision, details = interpret(data,lookup,day)
        except (ValueError,TypeError,KeyError,IndexError):
            continue
        parsed[day] = {'working':decision.working, 'late':decision.late, **details}
    if not parsed:
        fail(503,'Open-Meteo не вернул полный прогноз')
    changes = []
    with atomic(db):
        for day, forecast in parsed.items():
            previous = db.execute('SELECT state,forecast FROM shifts WHERE day=?',(day,)).fetchone()
            was_working = previous and previous['forecast'] and json.loads(previous['forecast'])['working']
            if previous and previous['state']=='open' and was_working is not False and not forecast['working']:
                changes.append(day)
            db.execute('INSERT INTO shifts(day,forecast,forecast_at) VALUES(?,?,?) '
                       'ON CONFLICT(day) DO UPDATE SET forecast=excluded.forecast,forecast_at=excluded.forecast_at',
                       (day,encode(forecast),at.isoformat()))
        chiefs = [r[0] for r in db.execute("SELECT id FROM profiles WHERE role='chief'")]
        if changes:
            notify(db,'weather:'+at.isoformat(),chiefs,'Прогноз ухудшился на '+', '.join(changes)+
                   '. Проверьте смены в миниаппе.')
    return len(parsed)
