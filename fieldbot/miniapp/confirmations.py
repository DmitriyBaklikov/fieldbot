"""Daily 18:00 Moscow confirmation, with durable per-booking deduplication."""
import json
from datetime import timedelta
from fastapi import HTTPException
from . import crew
from .db import atomic, setting, save_setting
from ..store import now


def key(day):return 'shift-confirmations:'+day


def records(db,day):return json.loads(setting(db,key(day),'{}'))


def request(db,day):
    crew.shift_date(day,editable=True)
    if day<=now().date().isoformat():raise HTTPException(409,'Выберите будущую смену')
    shift=db.execute('SELECT state FROM shifts WHERE day=?',(day,)).fetchone()
    if not shift or shift['state']!='open':raise HTTPException(409,'Смена не открыта')
    added=0
    with atomic(db):
        entries=records(db,day)
        for person in db.execute("SELECT p.id,p.full_name,r.queue_order FROM reservations r JOIN profiles p ON p.id=r.profile_id WHERE r.day=? AND r.state='booked'",(day,)).fetchall():
            ident=str(person['id'])
            old=entries.get(ident)
            target=crew.destination(db,person['id'])
            if old and old['booking']==person['queue_order'] and (old['reachable'] or not target or old['status']!='pending'):continue
            entries[ident]={'profile_id':person['id'],'full_name':person['full_name'],'status':'pending',
                            'booking':person['queue_order'],'requested_at':now().isoformat(),'reachable':bool(target)}
            if target:
                crew.enqueue(db,f'confirm-shift:{day}:{ident}:{person["queue_order"]}',tuple(target),
                    f'Подтвердите выход на смену {day}. Откройте миниапп → «Мои смены» и выберите «Выйду» или «Не выйду». При отказе запись отменяется и место освобождается.')
            added+=1
        if added:save_setting(db,key(day),json.dumps(entries,ensure_ascii=False))
    return {'requested':added,'total':len(entries)}


def scheduled(db,stamp):
    if stamp.hour<18:return
    day=(stamp.date()+timedelta(days=1)).isoformat()
    shift=db.execute("SELECT 1 FROM shifts WHERE day=? AND state='open'",(day,)).fetchone()
    if shift:request(db,day)


def view(db,day):
    entries=records(db,day)
    booked={str(r['profile_id']):dict(r) for r in db.execute(
        "SELECT p.full_name,r.profile_id,r.queue_order FROM reservations r JOIN profiles p ON p.id=r.profile_id WHERE r.day=? AND r.state='booked'",(day,))}
    rows=[]
    for ident,p in booked.items():
        record=entries.get(ident)
        rows.append(record if record and record['booking']==p['queue_order'] else
                    {'profile_id':p['profile_id'],'full_name':p['full_name'],'status':'not_requested'})
    rows.extend(dict(p,status='declined' if p['status']=='declined' else 'cancelled')
                for ident,p in entries.items() if ident not in booked)
    return {'day':day,'people':rows}


def mine(db,profile_id):
    rows=[]
    for day, in db.execute('SELECT day FROM shifts WHERE day>? ORDER BY day',(now().date().isoformat(),)):
        rows.extend(dict(p,day=day) for p in view(db,day)['people']
                    if p['profile_id']==profile_id and p['status'] in ('pending','confirmed','declined'))
    return rows


def respond(db,profile_id,day,answer):
    crew.shift_date(day,editable=True)
    if day<=now().date().isoformat():raise HTTPException(409,'Подтверждение доступно до дня смены')
    with atomic(db):
        entries=records(db,day);entry=entries.get(str(profile_id))
        if not entry:raise HTTPException(409,'Запрос подтверждения не найден')
        if entry['status']==answer:return {'status':answer}
        if entry['status']!='pending':raise HTTPException(409,'Ответ уже сохранён')
        booking=db.execute("SELECT queue_order FROM reservations WHERE day=? AND profile_id=? AND state='booked'",(day,profile_id)).fetchone()
        shift=db.execute('SELECT state FROM shifts WHERE day=?',(day,)).fetchone()
        if not booking or booking['queue_order']!=entry['booking'] or not shift or shift['state']!='open':
            raise HTTPException(409,'Запись или состояние смены изменились')
        if answer=='declined':crew.release(db,profile_id,day)
        entry.update(status=answer,answered_at=now().isoformat())
        save_setting(db,key(day),json.dumps(entries,ensure_ascii=False))
    return {'status':answer}
