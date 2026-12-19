"""Manual test report; default preview, both wineries, no money or local-name substitution."""
import argparse,hashlib,json
from decimal import Decimal,ROUND_HALF_UP
from datetime import date
from pathlib import Path
from fieldbot.app import Telegram
from fieldbot.miniapp.digital_winery import DigitalWineryGroup
from fieldbot.miniapp.db import open_db,atomic,setting,save_setting
from fieldbot.store import now

def build(day,data):
    def ha(value):return f"{Decimal(value).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP):.2f}".replace('.',',')
    assert {w['tenant_id'] for w in data['wineries']}=={'56','57'}
    lines=[f"Выработка команды за {date.fromisoformat(day).strftime('%d.%m.%Y')}:",'']
    for winery in data['wineries']:
        assert winery['date']==day
        lines.append(winery['tenant_name'])
        if not winery['people']:lines.append('В API DW нет строк выработки за эту дату.')
        for person in winery['people']:lines.append(f"• {person['full_name']} — {ha(person['hectares'])} га.")
        lines.extend([f"Итого по винодельне: {ha(winery['totals']['passed_hectares'])} га.",''])
    lines.extend([f"Итого за день: {ha(data['totals']['passed_hectares'])} га.",'','Тестовая отправка на реальных данных DW.'])
    return '\n'.join(lines)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--day',required=True);parser.add_argument('--send',action='store_true')
    args=parser.parse_args();date.fromisoformat(args.day)
    secret=json.loads(Path('/run/secrets/runtime').read_text())
    db_path='/data/miniapp.sqlite3'
    dw=DigitalWineryGroup(secret['MINIAPP_DW_REPORTS_BASE'],secret['MINIAPP_DW_REPORTS_TOKEN'],'56,57',db_path)
    data=dw.report_daily(args.day);body=build(args.day,data)
    if not args.send:
        print(body);print('\nPreview only: nothing sent.');return
    assert len(body)<=4096,'Report too long; do not send a partial report'
    assert any(w['people'] for w in data['wineries']),'No person rows in either winery'
    with open_db(db_path) as db:
        target=setting(db,'report-target-chat-id');assert target,'No selected recipient'
        chat_id=int(target);key=f'stakeholder-hectares-test:56-57:{args.day}:{chat_id}:v1'
        previous=setting(db,key)
        if previous:raise SystemExit('Existing delivery attempt: '+previous+'; not sending again')
        discovered=json.loads(setting(db,'telegram-group:'+target))
    telegram=Telegram(secret['MINIAPP_TELEGRAM_TOKEN'])
    chat=telegram.call('getChat',chat_id=chat_id)
    assert chat['title']==discovered['title'],'Recipient title changed: verify before sending'
    receipt={'status':'sending','day':args.day,'tenant_ids':['56','57'],'chat_id':chat_id,
             'started_at':now().isoformat(),'fingerprint':hashlib.sha256(body.encode()).hexdigest()}
    with open_db(db_path) as db:
        with atomic(db):
            assert not setting(db,key)
            save_setting(db,key,json.dumps(receipt))
    try:
        result=telegram.send(chat_id,body);assert result['chat']['id']==chat_id
    except Exception as error:
        receipt.update(status='uncertain',error_type=type(error).__name__)
        with open_db(db_path) as db:save_setting(db,key,json.dumps(receipt))
        raise SystemExit('Outcome uncertain: check the chat before any manual retry') from None
    receipt.update(status='sent',message_id=result['message_id'],sent_at=now().isoformat())
    with open_db(db_path) as db:save_setting(db,key,json.dumps(receipt))
    print(json.dumps(receipt))
if __name__=='__main__':main()
