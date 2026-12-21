"""Self-service report: resolve only the caller's explicitly linked DW identities."""
import hashlib
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from fastapi import HTTPException
from .crew import enqueue
from .db import atomic


def queue_personal(db,dw,day,owner,identity,messenger=None):
    account=db.execute('SELECT private_chat FROM accounts WHERE platform=? AND remote_id=?',identity).fetchone()
    if not account or not account['private_chat']:
        raise HTTPException(409,'Сначала запустите бота в личном чате')
    links={(r['tenant_id'],r['dw_person_id']) for r in db.execute(
        'SELECT tenant_id,dw_person_id FROM dw_tenant_person_links WHERE profile_id=?',(owner['id'],))}
    if not links:
        raise HTTPException(409,'Нет привязки к кликеру DW. Обратитесь к главному бригадиру')
    data=dw.report_daily(day)
    def ha(value):
        return format(Decimal(value).quantize(Decimal('.01'),rounding=ROUND_HALF_UP),'.2f').replace('.',',')
    lines=['Ваша выработка за '+date.fromisoformat(day).strftime('%d.%m.%Y')+':','']
    total=Decimal()
    for winery in data['wineries']:
        if winery['date']!=day:raise HTTPException(503,'DW вернула другую дату')
        bound=any(t==winery['tenant_id'] for t,_ in links)
        if not bound:
            lines.append(winery['tenant_name']+': кликер не привязан.')
            continue
        rows=[p for p in winery['people'] if (winery['tenant_id'],p['dw_person_id']) in links]
        if not rows:lines.append(winery['tenant_name']+': в табеле нет вашей выработки за эту дату.')
        for person in rows:
            total+=Decimal(person['hectares'])
            lines.append(winery['tenant_name']+': '+ha(person['hectares'])+' га.')
    lines.extend(['','Итого по доступным личным данным: '+ha(total)+' га.',
                  'Данные табеля DW; отчёт запрошен вами вручную.'])
    body='\n'.join(lines)
    fingerprint=hashlib.sha256(body.encode()).hexdigest()
    key=f'personal-request:{owner["id"]}:{identity[0]}:{identity[1]}:{day}:{fingerprint}'
    with atomic(db):
        enqueue(db,key,identity,body,report_day=day,report_view='worker:manual')
    if messenger is not None:
        messenger.deliver(db,only_key=key)
    record=db.execute('SELECT status FROM outbox WHERE key=?',(key,)).fetchone()
    return {'status':record['status']}
