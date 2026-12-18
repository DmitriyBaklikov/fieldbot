from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
from time import time_ns

from ..store import now
from .crew import destination, enqueue, notify
from .db import atomic, encode, save_setting, setting
from .vinolog import UpstreamError

LABELS = {'worker':'Личная выработка', 'foreman':'Выработка бригады',
          'chief':'Выработка и оплата', 'client':'Выработка бригады'}

def amount(value):
    if value is None:
        return None
    n = Decimal(str(value))
    if not n.is_finite() or abs(n) > Decimal('1000000000'):
        raise ValueError
    return n

def summarize(data):
    complete = data.get('complete')
    source = data.get('rows')
    if not isinstance(complete,bool) or not isinstance(source,list):
        raise UpstreamError('Табель Винолога вернул неполные данные')
    people = {}
    try:
        for record in source:
            ident, name = str(record['person_id']), record['full_name']
            if not ident or record['person_id'] is None or not isinstance(name,str) or not name.strip():
                raise ValueError
            row = people.setdefault((str(record.get('tenant_id','')),ident),{'person_id':ident,'full_name':name.strip(),
                                          'tenant_id':record.get('tenant_id'),'tenant_name':record.get('tenant_name'),'dw_person_id':record.get('dw_person_id'),
                                          'ha':[], 'pay':[], 'cells':set()})
            if row['full_name'] != name.strip():
                raise ValueError
            ha = amount(record.get('hectares'))
            if ha is not None and ha < 0:
                raise ValueError
            row['ha'].append(ha)
            row['pay'].append(amount(record.get('amount')))
            if record.get('cell'):
                row['cells'].add(str(record['cell']))
    except (TypeError,KeyError,ValueError,InvalidOperation):
        raise UpstreamError('В табеле Винолога есть некорректные данные') from None
    result = []
    for row in sorted(people.values(), key=lambda p:(p['full_name'],p['person_id'])):
        result.append({'person_id':row['person_id'],'full_name':row['full_name'],
                       'hectares':total(row['ha']),'amount':total(row['pay']),'cells':sorted(row['cells']),
                       **({k:row[k] for k in ('tenant_id','tenant_name','dw_person_id')} if row['tenant_id'] else {})})
    return {'complete':complete and all(row['hectares'] is not None and row['amount'] is not None for row in result),
            'rows':result, **({k:data[k] for k in ('source','tenant_totals','personal_precision') if k in data})}

def total(values):
    return str(sum(values,Decimal()).normalize()) if values and all(v is not None for v in values) else None

def readable(value):
    return str(Decimal(value).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)).replace('.',',')

def snapshot_for(db, day, vinolog):
    snapshot = summarize(vinolog.timesheet(day))
    known = {row['person_id'] for row in snapshot['rows']}
    booked = db.execute("SELECT p.* FROM reservations r JOIN profiles p ON p.id=r.profile_id "
                        "WHERE day=? AND r.state='booked'",(day,)).fetchall()
    for person in booked:
        if person['vinolog_id'] not in known:
            snapshot['rows'].append({'person_id':person['vinolog_id'],'full_name':person['full_name'],
                                     'hectares':None,'amount':None,'cells':[]})
            snapshot['complete'] = False
    snapshot['rows'].sort(key=lambda row:(row['full_name'],row['person_id']))
    return snapshot

def latest(db, day):
    return db.execute('SELECT * FROM reports WHERE day=? ORDER BY revision DESC LIMIT 1',(day,)).fetchone()

def view(db, day):
    row = latest(db, day)
    return ({'date':day, 'revision':row['revision'], 'status':row['status'],
             'approved_at':row['approved_at'], **json.loads(row['snapshot'])} if row else None)

def prepare(db, day, vinolog):
    started=time_ns()
    snapshot = snapshot_for(db,day,vinolog)
    payload = encode(snapshot)
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    with atomic(db):
        key='report-source:'+day
        if started < int(setting(db,key,'0')):
            return view(db,day)
        save_setting(db,key,started)
        old = latest(db,day)
        if old and old['fingerprint']==fingerprint:
            return view(db,day)
        revision = old['revision']+1 if old else 1
        db.execute("UPDATE reports SET status='superseded' WHERE day=? AND status='draft'",(day,))
        db.execute("INSERT INTO reports VALUES(?,?,?,?,'draft',NULL)",(day,revision,payload,fingerprint))
        # Approval happens in DW; there is no report-review section in the miniapp.
    return view(db,day)

def render(day, revision, role, snapshot, subject=None):
    rows = [r for r in snapshot['rows'] if role!='worker' or r['person_id']==subject]
    lines = []
    if not rows:
        lines.append('Данных о выработке пока нет.')
    for row in rows:
        hectares = readable(row['hectares'])+' га' if row['hectares'] is not None else 'данные о гектарах ожидаются'
        line = hectares if role=='worker' else row['full_name']+' — '+hectares
        if row.get('tenant_name'):
            line = row['tenant_name']+' · '+line
        if role == 'chief':
            payment = readable(row['amount'])+' ₽' if row['amount'] is not None else 'оплата ожидается'
            line += ' · '+payment
        if role in ('foreman','chief') and row['cells']:
            line += ' · клетки '+', '.join(row['cells'])
        lines.append(line)
    count = len(rows)
    complete = snapshot['complete'] if role!='worker' else bool(rows and all(r['hectares'] is not None for r in rows))
    if role!='worker' and count:
        hectares = sum((Decimal(r['hectares']) for r in rows if r['hectares'] is not None),Decimal())
        subtotal = ('Итого' if complete else 'По доступным данным')+' — '+readable(str(hectares))+' га'
        if role=='chief':
            pay = sum((Decimal(r['amount']) for r in rows if r['amount'] is not None),Decimal())
            subtotal += ' · '+readable(str(pay))+' ₽'
        lines.append(subtotal)
    if snapshot.get('tenant_totals') and role!='worker':
        for winery in snapshot['tenant_totals']:
            lines.append(winery['tenant_name']+' · точный итог DW — '+str(winery['passed_hectares']).replace('.',',')+' га')
    if snapshot.get('personal_precision'):
        lines.append('Индивидуальные гектары округлены в табеле DW; точные итоги показаны отдельно.')
    if not complete:
        lines.append('Часть данных ещё ожидается.')
    body = '\n'.join(lines)
    return f'{LABELS[role]} · {day}\n'+('Обновление отчёта\n' if revision>1 else '')+'\n'+body, body

def chunks(text, size=3500):
    while len(text)>size:
        end = text.rfind('\n',0,size)
        if end<1:
            end = size
        yield text[:end]
        text = text[end:].lstrip('\n')
    yield text

def approve(db, day, revision):
    with atomic(db):
        head = latest(db,day)
        if not head or head['revision']!=revision:
            from .crew import fail
            fail(409,'Отчёт обновился. Проверьте новую версию')
        if head['status']=='approved':
            return view(db,day)
        snapshot = json.loads(head['snapshot'])
        deliveries = {}
        impacted = {row['person_id'] for row in snapshot['rows']}
        for p in db.execute('SELECT * FROM profiles'):
            target = destination(db,p['id'])
            if target and (p['role']!='worker' or p['vinolog_id'] in impacted):
                deliveries[tuple(target)] = (p['role'],p['vinolog_id'])
        for a in db.execute('SELECT platform,remote_id FROM accounts WHERE client=1 AND private_chat=1'):
            deliveries.setdefault(tuple(a),('client',None))
        for (platform,remote_id),(role,subject) in deliveries.items():
            text, stable = render(day,revision,role,snapshot,subject)
            fingerprint = role+':'+hashlib.sha256(stable.encode()).hexdigest()
            existing = db.execute('SELECT 1 FROM outbox WHERE report_day=? AND platform=? AND remote_id=? '
                                  "AND report_view=? AND status!='cancelled'",
                                  (day,platform,remote_id,fingerprint)).fetchone()
            if existing:
                continue
            for index, chunk in enumerate(chunks(text)):
                enqueue(db,f'report:{day}:{revision}:{platform}:{remote_id}:{index}',(platform,remote_id),chunk,
                        report_day=day,report_view=fingerprint)
        db.execute("UPDATE reports SET status='approved',approved_at=? WHERE day=? AND revision=?",
                   (now().isoformat(),day,revision))
    return view(db,day)
