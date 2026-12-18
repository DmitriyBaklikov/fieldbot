import json,os,time,logging
from datetime import timedelta
from urllib.request import Request,urlopen
from urllib.error import HTTPError,URLError
from .store import Store,now
from .service import Service,RuleError
from .workflows import Workflows
from .reporting import Reports
from .ui import UI

HELP='''Команды:
/days — календарь
/my — мои записи
/book ГГГГ-ММ-ДД — записаться
/confirm ГГГГ-ММ-ДД — подтвердить завтра
/cancel ГГГГ-ММ-ДД — запросить отмену
/plan — план команды (администраторы)
Владелец: /invite, /approve ID, /role ID employee|admin|foreman
/day ДАТА on|off|auto ПРИЧИНА
/responsible ДАТА ID — ответственный
/noshow ДАТА ID — неявка
/transfer ДАТА КЛИКЕР ID ВРЕМЯ_ISO — передача
/stats НАЧАЛО КОНЕЦ — статистика
/disable ID — отключить пользователя
/approveplan ДАТА РЕВИЗИЯ — утвердить проект
/register КОД Имя Фамилия — регистрация по приглашению'''

class TelegramError(RuntimeError):
    def __init__(self,method,code):
        self.method,self.code=method,code
        super().__init__(f'Telegram {method}: error {code}')

class Telegram:
    def __init__(self,token):self.url=f'https://api.telegram.org/bot{token}/'
    def call(self,method,**payload):
        req=Request(self.url+method,json.dumps(payload).encode(),{'Content-Type':'application/json'})
        try:
            with urlopen(req,timeout=40) as r:result=json.load(r)
        except HTTPError as error:
            try:result=json.loads(error.read(65536))
            except Exception:raise TelegramError(method,error.code) from None
        except URLError:raise TelegramError(method,0) from None
        if not result.get('ok'):
            description=result.get('description','').lower()
            if method in ('editMessageText','editMessageReplyMarkup') and result.get('error_code')==400 and 'message is not modified' in description:
                return {'unchanged':True}
            raise TelegramError(method,result.get('error_code',0))
        return result['result']
    def send(self,uid,text,**kw): return self.call('sendMessage',chat_id=uid,text=text,**kw)

class App:
    def __init__(self,s,owner,telegram):
        self.s,self.v,self.t=s,Service(s,owner),telegram
        self.reports=Reports(s)
        self.flow=Workflows(self.v)
        self.live=None
        self.forecast=None
        self.daily=None
        if os.environ.get('FIELDBOT_LIVE')=='1':
            from .live import Live
            from .forecast import Forecast
            self.live=Live(self)
            self.forecast=Forecast(self.v)
            self.flow.adapter=self.live
            from .daily import Daily
            self.daily=Daily(self)
        self.ui=UI(self)
    def handle(self,update):
        if self.ui.handle(update):return
        callback=update.get('callback_query')
        if callback:
            uid=callback['from']['id']
            try:
                action,day=callback['data'].split(':',1)
                if action=='cancel':self.v.cancel(uid,day)
                else: raise RuleError('Неизвестное действие')
                self.t.call('answerCallbackQuery',callback_query_id=callback['id'],text='Запись отменена')
            except (ValueError,RuleError) as e:
                self.t.call('answerCallbackQuery',callback_query_id=callback['id'],text=str(e),show_alert=True)
            return
        m=update.get('message',{})
        if m.get('chat',{}).get('type')!='private' or not m.get('text'): return
        uid=m['from']['id'];parts=m['text'].split();cmd=parts[0].split('@')[0];args=parts[1:]
        try:
            if cmd=='/start':
                if args:self.t.send(uid,f'Введите /register {args[0]} Имя Фамилия')
                else:self.t.send(uid,HELP)
                return
            if cmd=='/register':self.v.register(uid,args[0],' '.join(args[1:]));out='Заявка отправлена на подтверждение.'
            elif cmd=='/help':out=HELP
            elif cmd=='/invite':out='Ссылка: https://t.me/'+self.t.call('getMe')['username']+'?start='+self.v.invite(uid)
            elif cmd=='/approve':self.v.approve(uid,int(args[0]));out='Доступ подтверждён.'
            elif cmd=='/role':self.v.role(uid,int(args[0]),args[1]);out='Роль изменена.'
            elif cmd=='/disable':self.flow.disable(uid,int(args[0]));out='Пользователь отключён.'
            elif cmd=='/responsible':self.flow.responsible(uid,args[0],int(args[1]));out='Ответственный назначен.'
            elif cmd=='/noshow':self.flow.no_show(uid,args[0],int(args[1]));out='Неявка отмечена.'
            elif cmd=='/transfer':self.v.transfer(uid,args[0],args[1],int(args[2]),args[3]);out='Передача зарегистрирована.'
            elif cmd=='/stats':out=self.flow.stats(uid,args[0],args[1])
            elif cmd=='/approveplan':self.flow.approve(uid,args[0],args[1]);out='План утверждён. Запись в Винолог ожидает подключения интеграции.'
            elif cmd=='/day':
                if args[1] not in ('on','off','auto'):raise RuleError('Укажите on, off или auto')
                if args[1]=='auto':
                    self.v.owner_only(uid)
                    from datetime import date
                    date.fromisoformat(args[0])
                    self.s.db.execute('UPDATE days SET manual=0 WHERE date=?',(args[0],))
                    self.s.audit(uid,'automatic_mode',{'date':args[0]})
                    out='Автоматическое управление включено. Новый прогноз ещё не получен.'
                else:
                    if args[1]=='off':
                        self.v.owner_only(uid)
                        self.t.send(uid,f'Отменить работу {args[0]}? Активных записей: '+str(self.s.db.execute("SELECT count(*) FROM bookings WHERE date=? AND status IN ('booked','confirmed')",(args[0],)).fetchone()[0])+'. Для подтверждения: /dayoff '+args[0]+' '+' '.join(args[2:]))
                        return
                    self.v.set_day(uid,args[0],True,True,' '.join(args[2:]));out='Рабочий день зафиксирован вручную.'
            elif cmd=='/dayoff':self.v.set_day(uid,args[0],False,True,' '.join(args[1:]));out='День отменён.'
            elif cmd=='/book':
                status=self.v.book(uid,args[0]);out={'booked':f'Вы записаны. Для завтра подтвердите: /confirm {args[0]}','confirmed':'Выход подтверждён. Назначение ожидает записи в Винолог.','waiting':'Вы в очереди.'}[status]
            elif cmd=='/confirm':self.v.confirm(uid,args[0]);out='Выход подтверждён.'
            elif cmd=='/cancel':
                self.v.user(uid)
                self.t.send(uid,f'Отменить запись на {args[0]}?',reply_markup={'inline_keyboard':[[{'text':'Да, отменить','callback_data':'cancel:'+args[0]}]]});return
            elif cmd=='/days':
                self.v.user(uid)
                rows=self.s.db.execute('SELECT * FROM days WHERE date>=? ORDER BY date LIMIT 14',(now().date().isoformat(),)).fetchall()
                out='\n'.join(f"{r['date']}: {'рабочий' if r['working'] else 'нерабочий'} — {r['reason']}" for r in rows) or 'График ещё не сформирован.'
            elif cmd=='/my':
                self.v.user(uid)
                out='\n'.join(f"{r['date']}: {r['status']}" for r in self.s.db.execute('SELECT date,status FROM bookings WHERE user_id=? ORDER BY date DESC LIMIT 30',(uid,))) or 'Записей нет.'
            elif cmd=='/plan':
                self.v.admin(uid)
                out='\n'.join(f"{r['date']} — {r['name']}: {r['status']}" for r in self.s.db.execute('SELECT b.date,u.name,b.status FROM bookings b JOIN users u ON u.id=b.user_id WHERE b.date>=? ORDER BY b.date,u.name LIMIT 100',(now().date().isoformat(),))) or 'Записей нет.'
            else:out=HELP
            self.t.send(uid,out[:4000])
        except (RuleError,ValueError,IndexError) as e:self.t.send(uid,str(e) if not isinstance(e,IndexError) else 'Не хватает аргументов. /help')
    def process_update(self,update):
        try:
            self.handle(update)
        except Exception as error:
            logging.error('Update %s failed (%s)',update['update_id'],type(error).__name__)
            message=update.get('message',{})
            callback=update.get('callback_query',{})
            recipient=callback.get('from',{}).get('id') or (message.get('chat',{}).get('id') if message.get('chat',{}).get('type')=='private' else None)
            if recipient:
                self.s.send(f'update-error:{update["update_id"]}',recipient,'Не удалось завершить действие. Откройте меню и проверьте его результат перед повтором. Остальные кнопки продолжают работать.')
            self.s.audit(None,'update_failed',{'update_id':update['update_id'],'error_type':type(error).__name__})
        self.s.setmeta('telegram_offset',update['update_id']+1)
    def tick(self):
        at=now()
        if self.forecast:
            # Catch up once per calendar day after 10; Sunday covers next week too.
            key='forecast-daily:'+at.date().isoformat()
            if at.hour>=10 and not self.s.db.execute('SELECT 1 FROM jobs WHERE key=?',(key,)).fetchone():
                retry=float(self.s.getmeta('forecast_retry','0'))
                if at.timestamp()>=retry:
                    try:
                        self.forecast.update(None if at.weekday()==6 else [(at.date()+timedelta(days=1)).isoformat()])
                        self.ui.refresh_calendars()
                        self.s.db.execute('INSERT OR IGNORE INTO jobs VALUES(?,?)',(key,at.isoformat()))
                    except Exception:
                        self.s.setmeta('forecast_retry',at.timestamp()+600)
                        self.s.send(key+':error',self.v.owner,'Не удалось обновить прогноз. Текущие статусы сохранены. Повтор через 10 минут.')
        tomorrow=(at.date()+timedelta(days=1)).isoformat()
        for hour in (18,20,22):
            key=f'{at.date()}:deadline:{hour}'
            if at.hour<hour or self.s.db.execute('SELECT 1 FROM jobs WHERE key=?',(key,)).fetchone():continue
            with self.s.transaction() as db:
                day=db.execute('SELECT * FROM days WHERE date=?',(tomorrow,)).fetchone()
                if day and day['working']:
                    if hour in (18,20) and at.hour<22:
                        for b in db.execute("SELECT user_id FROM bookings WHERE date=? AND status='booked'",(tomorrow,)).fetchall():
                            self.s.send(f'{key}:{b[0]}',b[0],f'Завтра {tomorrow}: подтвердите выход до 22:00. /confirm {tomorrow}')
                    elif hour==22:
                        db.execute("UPDATE bookings SET status='unconfirmed' WHERE date=? AND status='booked'",(tomorrow,))
                        users=db.execute("SELECT u.name FROM bookings b JOIN users u ON u.id=b.user_id WHERE b.date=? AND b.status='confirmed'",(tomorrow,)).fetchall()
                        self.s.send(key,self.v.owner,f'{tomorrow}. Подтвердились: '+(', '.join(r[0] for r in users) or 'никто')+'. Интеграция назначения пока не подключена.')
                db.execute('INSERT INTO jobs VALUES(?,?)',(key,at.isoformat()))
        self.flow.process()
        if self.daily:self.daily.tick()
        # Only reports are deferred at night; operational confirmations remain immediate.
        for row in self.s.db.execute('SELECT * FROM outbox WHERE sent=0 ORDER BY id').fetchall():
            if row['report'] and (at.hour>=22 or at.hour<9):continue
            try:self.t.send(row['recipient'],row['body'],**({'reply_markup':json.loads(row['reply_markup'])} if row['reply_markup'] else {}))
            except Exception:
                logging.warning('Delivery failed for outbox item %s',row['id']);continue
            self.s.db.execute('UPDATE outbox SET sent=1 WHERE id=?',(row['id'],))

def main():
    token=os.environ.get('TELEGRAM_BOT_TOKEN','');owner=int(os.environ.get('OWNER_TELEGRAM_ID','0'))
    if not token or not owner:raise SystemExit('Set TELEGRAM_BOT_TOKEN and OWNER_TELEGRAM_ID; see .env.example')
    s=Store(os.environ.get('DATABASE_PATH','fieldbot.sqlite3'))
    s.db.execute("INSERT INTO users VALUES(?,?,'owner',1) ON CONFLICT(id) DO UPDATE SET role='owner',active=1",(owner,'Владелец'))
    app=App(s,owner,Telegram(token))
    while True:
        try:
            updates=app.t.call('getUpdates',offset=int(s.getmeta('telegram_offset','0')),timeout=10,allowed_updates=['message','callback_query'])
            for update in updates:
                app.process_update(update)
            app.tick()
        except KeyboardInterrupt:return
        except Exception as error:
            # Never log HTTP URLs: Telegram URLs contain the bot token.
            logging.error('Background operation failed (%s); retrying in 5 seconds',type(error).__name__)
            time.sleep(5)
