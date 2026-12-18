from time import time
from fastapi import HTTPException
from .crew import normalize_phone, account, shift_date
from .db import atomic


def request_phone_link(db, identity, phone):
    phone = normalize_phone(phone)
    with atomic(db):
        entry = account(db,*identity)
        if not entry or not entry['private_chat']:
            raise HTTPException(409,'Сначала запустите бота в личном чате')
        if entry['profile_id']:
            return {'linked':True}
        matches = [r['id'] for r in db.execute('SELECT id,phone FROM profiles') if normalize_phone(r['phone'])==phone]
        if not matches:
            raise HTTPException(404,'Профиль с таким номером не найден. Проверьте номер или зарегистрируйтесь')
        if len(matches)!=1:
            raise HTTPException(409,'Номер указан у нескольких профилей. Обратитесь к главному бригадиру')
        target=matches[0]
        if db.execute('SELECT 1 FROM accounts WHERE profile_id=? AND platform=?',(target,identity[0])).fetchone():
            raise HTTPException(409,'У профиля уже есть аккаунт этого мессенджера')
        db.execute('INSERT INTO phone_links(platform,remote_id,profile_id,expiry) VALUES(?,?,?,?) '
                   'ON CONFLICT(platform,remote_id) DO UPDATE SET profile_id=excluded.profile_id,expiry=excluded.expiry',
                   (*identity,target,int(time())+600))
    return {'pending':True}


def resolve_phone_link(db, owner_id, request_id, approve):
    with atomic(db):
        row=db.execute('SELECT * FROM phone_links WHERE id=? AND profile_id=? AND expiry>?',
                       (request_id,owner_id,int(time()))).fetchone()
        if not row:
            raise HTTPException(404,'Запрос истёк или уже обработан')
        if approve:
            entry=account(db,row['platform'],row['remote_id'])
            if not entry or entry['profile_id']:
                raise HTTPException(409,'Этот аккаунт уже привязан')
            if db.execute('SELECT 1 FROM accounts WHERE profile_id=? AND platform=?',(owner_id,row['platform'])).fetchone():
                raise HTTPException(409,'У профиля уже есть аккаунт этого мессенджера')
            db.execute('UPDATE accounts SET profile_id=? WHERE platform=? AND remote_id=?',
                       (owner_id,row['platform'],row['remote_id']))
        db.execute('DELETE FROM phone_links WHERE id=?',(request_id,))
    return {'linked':approve}


def save_shift_details(db, person, day, values):
    shift_date(day,editable=True)
    with atomic(db):
        row=db.execute('SELECT foreman_id FROM shifts WHERE day=?',(day,)).fetchone()
        if person['role']!='chief' and not (person['role']=='foreman' and row and row['foreman_id']==person['id']):
            raise HTTPException(403,'Комментарий может менять ответственный бригадир или главный бригадир')
        db.execute('INSERT OR IGNORE INTO shifts(day) VALUES(?)',(day,))
        db.execute('INSERT INTO shift_details VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET '
                   'meeting_place=excluded.meeting_place,meeting_time=excluded.meeting_time,'
                   'work_comment=excluded.work_comment,updated_by=excluded.updated_by',
                   (day,values.meeting_place.strip(),values.meeting_time,values.work_comment.strip(),person['id']))
    return {'saved':True}
