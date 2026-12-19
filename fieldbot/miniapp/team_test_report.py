"""Explicit chief-only test delivery, no DW approval and no automatic resend."""
import json,hashlib
from datetime import date
from decimal import Decimal,ROUND_HALF_UP
from fastapi import HTTPException
from ..app import Telegram,TelegramError
from ..store import now
from .db import atomic,setting,save_setting

def build(day,data):
    def ha(value):return f"{Decimal(value).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP):.2f}".replace('.',',')
    if {w['tenant_id'] for w in data['wineries']}!={'56','57'}:
        raise HTTPException(503,'Не получены данные обеих виноделен')
    lines=[f"Выработка команды за {date.fromisoformat(day).strftime('%d.%m.%Y')}:",'']
    for winery in data['wineries']:
        if winery['date']!=day:raise HTTPException(503,'DW вернула другую дату')
        lines.append(winery['tenant_name'])
        if not winery['people']:lines.append('В API DW нет строк выработки за эту дату.')
        for person in winery['people']:lines.append(f"• {person['full_name']} — {ha(person['hectares'])} га.")
        lines.extend([f"Итого по винодельне: {ha(winery['totals']['passed_hectares'])} га.",''])
    lines.extend([f"Итого за день: {ha(data['totals']['passed_hectares'])} га.",'','Тестовая отправка на реальных данных DW.'])
    return '\n'.join(lines)

def send_test(db,config,dw,day,actor):
    target=setting(db,'report-target-chat-id')
    if not target or not config.telegram_token:raise HTTPException(503,'Чат отчётов или Telegram не настроен')
    chat_id=int(target)
    key=f'stakeholder-hectares-test:56-57:{day}:{chat_id}:v1'
    def existing():
        raw=setting(db,key)
        if raw:
            record=json.loads(raw)
            return {'status':record['status'],'message_id':record.get('message_id'),'duplicate':True}
    previous=existing()
    if previous:return previous
    data=dw.report_daily(day)
    if not any(w['people'] for w in data['wineries']):raise HTTPException(409,'В обеих винодельнях нет строк выработки за эту дату')
    text=build(day,data)
    if len(text)>4096:raise HTTPException(409,'Отчёт слишком длинный для одного сообщения')
    known=setting(db,'telegram-group:'+target)
    if not known:raise HTTPException(503,'Не подтверждён чат отчётов')
    telegram=Telegram(config.telegram_token)
    try:chat=telegram.call('getChat',chat_id=chat_id)
    except TelegramError:raise HTTPException(503,'Не удалось проверить чат Telegram') from None
    if chat['title']!=json.loads(known)['title']:raise HTTPException(409,'Название чата изменилось. Проверьте получателя')
    record={'status':'sending','day':day,'tenant_ids':['56','57'],'chat_id':chat_id,'actor':actor,
            'started_at':now().isoformat(),'fingerprint':hashlib.sha256(text.encode()).hexdigest()}
    with atomic(db):
        previous=existing()
        if previous:return previous
        save_setting(db,key,json.dumps(record))
    try:
        result=telegram.send(chat_id,text)
        if result['chat']['id']!=chat_id:raise ValueError('Unexpected destination')
    except Exception as error:
        record['status']='rejected' if isinstance(error,TelegramError) and error.code in (400,401,403,404) else 'uncertain'
    else:record.update(status='sent',message_id=result['message_id'],sent_at=now().isoformat())
    save_setting(db,key,json.dumps(record))
    return {'status':record['status'],'message_id':record.get('message_id'),'duplicate':False}
