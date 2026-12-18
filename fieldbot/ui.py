"""Button-driven Telegram screens. All mutations still use server-side services."""
from datetime import date,timedelta
import json
from .store import now
from .service import RuleError

STATUS={'booked':'Записан · нужно подтвердить','confirmed':'Выход подтверждён','waiting':'В очереди','notified':'Место освободилось','cancelled':'Вы отменили запись','day_cancelled':'Работа отменена','unconfirmed':'Не подтверждён','no_show':'Не вышел'}
DAYS=['Пн','Вт','Ср','Чт','Пт','Сб','Вс']

def button(text,data):return {'text':text,'callback_data':data}
def markup(rows):return {'inline_keyboard':rows}
def pretty(day):
    d=date.fromisoformat(day)
    return f'{DAYS[d.weekday()]}, {d:%d.%m}'

class UI:
    def __init__(self,app):
        self.a=app;self.s=app.s;self.v=app.v;self.t=app.t
        from .live_ui import LiveUI
        self.liveui=LiveUI(self)
    def send(self,uid,text,rows=None):
        return self.t.send(uid,text,reply_markup=markup(rows or [[button('← Главное меню','ui:home')]]))
    def home(self,uid):
        u=self.v.user(uid)
        keyboard=[['📅 Записаться на работу','🗓 Мой график'],['📊 Моя выработка']]
        if uid==self.v.owner or u['role'] in ('admin','foreman'):keyboard+=[['👥 План бригады','📈 Статистика']]
        if uid==self.v.owner:
            keyboard=[['🧪 Проверить весь цикл']]+keyboard+[['⚙️ Рабочие дни','👤 Участники'],['🔗 Пригласить сотрудника'],['🌦 Погода','🍇 Винолог']]
            self.t.send(uid,'Проверка полного цикла на тестовом стенде. Начните здесь:',reply_markup=markup([[button('🧪 Проверить весь цикл','ui:live:wizard')]]))
        role={'owner':'владелец','foreman':'бригадир','admin':'администратор','employee':'сотрудник'}.get(u['role'],u['role'])
        self.t.send(uid,f'Главное меню\nВаша роль: {role}.\n\nВыберите действие кнопкой ниже.',reply_markup={'keyboard':[[{'text':x} for x in row] for row in keyboard],'resize_keyboard':True,'is_persistent':True})
    def calendar(self,uid,mode='book',week=0,message_id=None):
        self.v.user(uid)
        if mode in ('plan','manage'):self.v.admin(uid)
        if mode=='manage':self.v.owner_only(uid)
        if week not in (0,1):raise RuleError('Недоступная неделя')
        start=now().date()-timedelta(days=now().weekday())+timedelta(days=week*7)
        end=start+timedelta(days=6)
        title={'book':'Запись на работу','my':'Мой график','plan':'План бригады','manage':'Рабочие дни'}[mode]
        rows=[]
        for i in range(7):
            d=start+timedelta(days=i);day=d.isoformat()
            state=self.s.db.execute('SELECT working FROM days WHERE date=?',(day,)).fetchone()
            booking=self.s.db.execute('SELECT status FROM bookings WHERE date=? AND user_id=?',(day,uid)).fetchone()
            count=self.s.db.execute("SELECT count(*) FROM bookings WHERE date=? AND status IN ('booked','confirmed')",(day,)).fetchone()[0]
            icon='🔒' if d<now().date() else ('🟢' if state and state[0] else '🔴')
            suffix=STATUS.get(booking[0],booking[0]) if mode=='my' and booking else f'{count}/10'
            label=f'{icon} {pretty(day)} · {suffix}'
            rows.append([button(label,f'ui:day:{mode}:{day}')])
        rows.append([button(('● ' if week==0 else '')+'Эта неделя',f'ui:cal:{mode}:0'),button(('● ' if week==1 else '')+'Следующая',f'ui:cal:{mode}:1')])
        rows.append([button('← Главное меню','ui:home')])
        text=f'{title}\n{start:%d.%m} — {end:%d.%m}\n\n🟢 Рабочий · 🔴 Нерабочий · 🔒 Прошедший\n'+('Прошедшие дни доступны только для просмотра. Для планирования выберите сегодня или будущую дату.' if mode=='manage' else 'Выберите день, чтобы посмотреть детали.')
        if message_id is not None:
            self.t.call('editMessageText',chat_id=uid,message_id=message_id,text=text,reply_markup=markup(rows))
        else:
            response=self.send(uid,text,rows)
            if isinstance(response,dict) and response.get('message_id'):
                self.s.setmeta(f'ui-calendar:{uid}:{mode}:{week}',str(response['message_id']))
    def refresh_calendars(self):
        for entry in self.s.db.execute("SELECT key,value FROM meta WHERE key LIKE 'ui-calendar:%'").fetchall():
            _,uid,mode,week=entry['key'].split(':')
            try:self.calendar(int(uid),mode,int(week),int(entry['value']))
            except Exception:pass

    def day(self,uid,mode,day):
        self.v.user(uid);d=date.fromisoformat(day)
        if mode not in ('book','my','plan','manage'):raise RuleError('Неизвестный экран')
        if mode in ('plan','manage'):self.v.admin(uid)
        if mode=='manage':self.v.owner_only(uid)
        state=self.s.db.execute('SELECT * FROM days WHERE date=?',(day,)).fetchone()
        booking=self.s.db.execute('SELECT status FROM bookings WHERE date=? AND user_id=?',(day,uid)).fetchone()
        count=self.s.db.execute("SELECT count(*) FROM bookings WHERE date=? AND status IN ('booked','confirmed')",(day,)).fetchone()[0]
        working=bool(state and state['working'])
        text=f'{pretty(day)}\n'+('🔒 Прошедший день' if d<now().date() else ('🟢 Рабочий день' if working else '🔴 Нерабочий день'))
        if state and state['reason']:text+='\n'+state['reason']
        if state:text+='\nРешение: '+('зафиксировано владельцем' if state['manual'] else 'по прогнозу погоды')
        text+=f'\n\nЗанято мест: {count} из 10'
        if booking:text+='\nВаша запись: '+STATUS.get(booking[0],booking[0])
        rows=[]
        if mode in ('book','my'):
            if booking and booking[0] in ('booked','confirmed','waiting'):
                if booking[0]=='booked' and d==now().date()+timedelta(days=1) and now().hour<22:
                    rows.append([button('✅ Подтвердить выход',f'ui:confirm:{day}')])
                if d>=now().date():rows.append([button('Отменить запись',f'ui:askcancel:{day}')])
            elif working and now().date()<d:
                late=d==now().date()+timedelta(days=1) and now().hour>=22
                rows.append([button('Встать в очередь' if count>=10 else ('✅ Занять место и подтвердить' if late else '📝 Записаться'),f'ui:book:{day}')])
        if mode=='plan':
            people=self.s.db.execute('SELECT u.name,b.status,u.id FROM bookings b JOIN users u ON u.id=b.user_id WHERE b.date=? ORDER BY b.created',(day,)).fetchall()
            text+='\n\n'+('\n'.join(f'{r["name"]} — {STATUS.get(r["status"],r["status"])}' for r in people) or 'Пока никто не записался.')
            if d==now().date():
                for r in people:
                    if r['status']=='confirmed':rows.append([button('Не вышел: '+r['name'][:30],f'ui:askabsent:{day}:{r["id"]}')])
        if mode=='manage' and d<now().date():
            text+='\n\n🔒 Этот день уже прошёл. Изменять его нельзя. Выберите сегодня или будущий день.'
        if mode=='plan' and uid==self.v.owner and d>=now().date():
            rows.append([button('＋ Добавить участника в выезд',f'ui:live:add:{day}')])
            rows.append([button('📟 Распределить наряды',f'ui:live:draft:{day}')])
            rows.append([button('📊 Факт, отчёт и комментарии',f'ui:live:facts:{day}')])
        if mode=='manage' and d>=now().date():
            rows.append([button('Отменить работу' if working else '🟢 Сделать рабочим',f'ui:askday:{day}:{0 if working else 1}')])
            rows.append([button('Вернуть автоматическое управление',f'ui:auto:{day}')])
            rows.append([button('🌦 Прогноз на этот день',f'ui:weather:{day}')])
            rows.append([button('👥 Состав и наряды',f'ui:day:plan:{day}')])
        week=0 if d<now().date()-timedelta(days=now().weekday())+timedelta(days=7) else 1
        rows.append([button('← К неделе',f'ui:cal:{mode}:{week}')])
        self.send(uid,text[:3900],rows)
    def personal(self,uid):
        self.v.user(uid);results=[]
        for r in self.s.db.execute('SELECT date,payload FROM reports ORDER BY date DESC LIMIT 30'):
            for person in json.loads(r['payload']):
                if person['user']==uid:
                    from .reporting import number
                    from decimal import Decimal
                    results.append(f'{pretty(r["date"])} — '+('требуется проверка' if person['disputed'] else number(Decimal(person['hectares']))+' га'))
        self.send(uid,'Моя выработка\n\n'+('\n'.join(results) if results else 'Отчётов пока нет. Здесь появятся ваши гектары после обработки данных за день.'))
    def people(self,uid):
        self.v.owner_only(uid)
        rows=[]
        for u in self.s.db.execute('SELECT * FROM users WHERE id!=? ORDER BY active,name LIMIT 40',(self.v.owner,)):
            rows.append([button(('✅ ' if u['active'] else '⏳ ')+u['name'][:40],f'ui:person:{u["id"]}')])
        rows+=[[button('Изменить моё ФИО','ui:myname')],[button('🔗 Создать приглашение','ui:invite')],[button('← Главное меню','ui:home')]]
        self.send(uid,'Участники\nВыберите человека для проверки доступа и роли.' if len(rows)>2 else 'Участники\nПока здесь только вы. Создайте приглашение для сотрудника.',rows)
    def person(self,uid,target):
        self.v.owner_only(uid)
        u=self.s.db.execute('SELECT * FROM users WHERE id=?',(target,)).fetchone()
        if not u:raise RuleError('Пользователь не найден')
        roles={'employee':'Сотрудник','admin':'Администратор','foreman':'Бригадир','owner':'Владелец'}
        rows=[]
        if not u['active']:rows.append([button('Подтвердить доступ',f'ui:approve:{target}')])
        if target!=self.v.owner:
            rows.append([button(roles[r],f'ui:role:{target}:{r}') for r in ('employee','admin','foreman')])
            if u['active']:rows.append([button('Отключить доступ',f'ui:askdisable:{target}')])
        rows.append([button('← Участники','ui:people')])
        self.send(uid,f'{u["name"]}\nРоль: {roles.get(u["role"],u["role"])}\nДоступ: '+('открыт' if u['active'] else 'не подтверждён'),rows)
    def stats(self,uid):
        self.v.admin(uid)
        self.send(uid,'Статистика бригады\nВыберите период.',[[button('Сегодня','ui:stats:day'),button('Эта неделя','ui:stats:week')],[button('Этот месяц','ui:stats:month'),button('Другой период','ui:stats:custom')],[button('← Главное меню','ui:home')]])
    def dispatch(self,uid,data):
        p=data.split(':');action=p[1]
        self.v.user(uid)
        self.s.setmeta(f'ui-input:{uid}','')
        if action=='live':
            try:self.liveui.handle(uid,p)
            except (RuleError,ValueError):raise
            except Exception:raise RuleError('Винолог сейчас недоступен или сессия истекла. Действие не подтверждено; проверьте состояние операций.')
            return
        if action=='weather':
            self.v.owner_only(uid)
            if not self.a.forecast:raise RuleError('Источник погоды ещё не подключён')
            day=p[2] if len(p)>2 else (now().date()+timedelta(days=1)).isoformat()
            self.a.forecast.update()
            self.refresh_calendars()
            self.send(uid,self.a.forecast.describe(day),[[button('🔄 Обновить прогноз и график','ui:forecastupdate')],[button('← К дню',f'ui:day:manage:{day}')]])
        elif action=='forecastupdate':
            self.v.owner_only(uid)
            if not self.a.forecast:raise RuleError('Источник погоды ещё не подключён')
            self.t.send(uid,'Получаю прогноз Open-Meteo…')
            try:days=self.a.forecast.update(force=True)
            except Exception:raise RuleError('Прогноз сейчас недоступен. Статусы дней сохранены; попробуйте позже.')
            self.refresh_calendars()
            self.send(uid,f'Прогноз применён к календарю для {len(days)} дней. Подходящие дни стали рабочими автоматически. Ручные решения владельца сохранены.',[[button('Открыть календарь','ui:cal:manage:0')],[button('Следующая неделя','ui:cal:manage:1')]])
        elif action=='home':self.home(uid)
        elif action=='cal':self.calendar(uid,p[2],int(p[3]))
        elif action=='day':self.day(uid,p[2],p[3])
        elif action=='book':
            result=self.v.book(uid,p[2])
            text={'booked':'Вы записаны. Накануне попросим подтвердить выход.','confirmed':'Выход подтверждён.','waiting':'Вы в очереди. Если место освободится, пришлём уведомление.'}[result]
            rows=[]
            if result=='booked' and date.fromisoformat(p[2])==now().date()+timedelta(days=1) and now().hour<22:
                rows.append([button('✅ Подтверждаю выход',f'ui:confirm:{p[2]}')])
            rows.append([button('Посмотреть запись',f'ui:day:my:{p[2]}')])
            self.send(uid,pretty(p[2])+'\n\n'+text,rows)
        elif action=='confirm':self.v.confirm(uid,p[2]);self.day(uid,'my',p[2])
        elif action=='askcancel':
            self.send(uid,f'Отменить вашу запись на {pretty(p[2])}?',[[button('Да, отменить',f'ui:cancel:{p[2]}')],[button('Оставить запись',f'ui:day:my:{p[2]}')]])
        elif action=='cancel':self.v.cancel(uid,p[2]);self.day(uid,'my',p[2])
        elif action=='askday':
            self.v.owner_only(uid)
            count=self.s.db.execute("SELECT count(*) FROM bookings WHERE date=? AND status IN ('booked','confirmed')",(p[2],)).fetchone()[0]
            self.send(uid,f'{"Открыть" if p[3]=="1" else "Отменить"} работу на {pretty(p[2])}?\nАктивных записей: {count}.',[[button('Подтвердить',f'ui:setday:{p[2]}:{p[3]}')],[button('Назад',f'ui:day:manage:{p[2]}')]])
        elif action=='setday':
            if p[3] not in ('0','1'):raise RuleError('Неверное действие')
            self.v.set_day(uid,p[2],p[3]=='1',True,'Решение владельца');self.refresh_calendars();self.day(uid,'manage',p[2])
        elif action=='auto':
            self.v.owner_only(uid);d=date.fromisoformat(p[2])
            if d<now().date():raise RuleError('Прошедший день доступен только для просмотра')
            self.s.db.execute('UPDATE days SET manual=0 WHERE date=?',(p[2],));self.s.audit(uid,'automatic_mode',{'date':p[2]})
            if self.a.forecast:
                self.a.forecast.update()
            self.refresh_calendars()
            self.send(uid,'Автоматическое управление включено. Статус определяется прогнозом.',[[button('К дню',f'ui:day:manage:{p[2]}')]])
        elif action=='myname':
            self.v.owner_only(uid);self.s.setmeta(f'ui-input:{uid}','myname')
            self.send(uid,'Введите ваше ФИО точно как в таблице оплаты.',[[button('Отмена','ui:stopinput')]])
        elif action=='people':self.people(uid)
        elif action=='person':self.person(uid,int(p[2]))
        elif action=='requestapprove':
            self.v.approve(uid,int(p[2]));self.send(uid,'Заявка принята. Доступ сотруднику открыт.')
        elif action=='requestreject':
            self.v.reject_request(uid,int(p[2]));self.send(uid,'Заявка отклонена.')
        elif action=='approve':self.v.owner_only(uid);self.v.approve(uid,int(p[2]));self.person(uid,int(p[2]))
        elif action=='role':self.v.role(uid,int(p[2]),p[3]);self.person(uid,int(p[2]))
        elif action=='askdisable':
            self.v.owner_only(uid)
            self.send(uid,'Отключить доступ? Будущие записи будут отменены.',[[button('Да, отключить',f'ui:disable:{p[2]}')],[button('Назад',f'ui:person:{p[2]}')]])
        elif action=='disable':self.flow_disable(uid,int(p[2]))
        elif action=='invite':
            code=self.v.invite(uid);username=self.t.call('getMe')['username']
            self.send(uid,'Отправьте эту персональную ссылку одному сотруднику:\n\nhttps://t.me/'+username+'?start='+code+'\n\nПосле ввода ФИО подтвердите заявку в разделе «Участники».')
        elif action=='askabsent':
            self.v.admin(uid)
            self.send(uid,'Отметить, что сотрудник не вышел?',[[button('Да, не вышел',f'ui:absent:{p[2]}:{p[3]}')],[button('Назад',f'ui:day:plan:{p[2]}')]])
        elif action=='absent':self.a.flow.no_show(uid,p[2],int(p[3]));self.day(uid,'plan',p[2])
        elif action=='stats':
            self.v.admin(uid);today=now().date();period=p[2]
            if period=='custom':
                self.s.setmeta(f'ui-input:{uid}','stats')
                self.send(uid,'Введите две даты через пробел:\nНапример: 01.12.2026 10.12.2026',[[button('Отмена','ui:stopinput')]])
            else:
                start={'day':today,'week':today-timedelta(days=today.weekday()),'month':today.replace(day=1)}.get(period)
                if start is None:raise RuleError('Неверный период')
                self.send(uid,self.a.flow.stats(uid,start.isoformat(),today.isoformat()),[[button('← Выбрать период','ui:statsmenu')]])
        elif action=='statsmenu':self.stats(uid)
        elif action=='personal':self.personal(uid)
        elif action=='stopinput':self.s.setmeta(f'ui-input:{uid}','');self.home(uid)
        else:raise RuleError('Эта кнопка устарела. Откройте главное меню.')
    def flow_disable(self,uid,target):self.a.flow.disable(uid,target);self.people(uid)
    def handle(self,update):
        cb=update.get('callback_query')
        if cb and cb.get('data','').startswith('ui:'):
            uid=cb['from']['id']
            try:
                self.t.call('answerCallbackQuery',callback_query_id=cb['id'])
            except Exception:pass
            try:
                message=cb.get('message',{})
                day_buttons=[b for row in message.get('reply_markup',{}).get('inline_keyboard',[]) for b in row if b.get('callback_data','').startswith('ui:day:')]
                if len(day_buttons)==7 and message.get('message_id'):
                    mode=day_buttons[0]['callback_data'].split(':')[2]
                    first=min(date.fromisoformat(b['callback_data'].split(':')[3]) for b in day_buttons)
                    week=(first-(now().date()-timedelta(days=now().weekday()))).days//7
                    if week in (0,1):
                        self.s.setmeta(f'ui-calendar:{uid}:{mode}:{week}',str(message['message_id']))
                        self.calendar(uid,mode,week,message['message_id'])
                self.dispatch(uid,cb['data'])
            except (RuleError,ValueError,IndexError) as e:
                text=str(e) if isinstance(e,RuleError) else 'Не удалось выполнить действие. Откройте меню заново.'
                self.send(uid,text)
                try:self.t.call('answerCallbackQuery',callback_query_id=cb['id'],text=text[:180],show_alert=True)
                except Exception:pass
            return True
        if cb:return False
        m=update.get('message',{})
        if m.get('chat',{}).get('type')!='private' or not m.get('text'):return False
        uid=m['from']['id'];text=m['text'].strip();command=text.split()[0].split('@')[0] if text else ''
        try:
            if command=='/start' and len(text.split())>1:
                code=text.split()[1]
                self.s.setmeta(f'ui-input:{uid}','register:'+code)
                self.send(uid,'Добро пожаловать!\nВведите имя и фамилию одним сообщением. После проверки бригадир откроет доступ.',[])
                return True
            routes={'/test':lambda:self.dispatch(uid,'ui:live:wizard'),'🧪 Проверить весь цикл':lambda:self.dispatch(uid,'ui:live:wizard'),'🌦 Погода':lambda:self.dispatch(uid,'ui:weather'),'🍇 Винолог':lambda:self.dispatch(uid,'ui:live:home'),'📅 Записаться на работу':lambda:self.calendar(uid,'book'),'🗓 Мой график':lambda:self.calendar(uid,'my'),'📊 Моя выработка':lambda:self.personal(uid),'👥 План бригады':lambda:self.calendar(uid,'plan'),'📈 Статистика':lambda:self.stats(uid),'⚙️ Рабочие дни':lambda:self.calendar(uid,'manage'),'👤 Участники':lambda:self.people(uid),'🔗 Пригласить сотрудника':lambda:self.dispatch(uid,'ui:invite'),'/days':lambda:self.calendar(uid,'book'),'/my':lambda:self.calendar(uid,'my'),'/plan':lambda:self.calendar(uid,'plan')}
            if command in ('/start','/menu','/help') or text=='Главное меню':
                self.s.setmeta(f'ui-input:{uid}','');self.home(uid);return True
            if text in routes:routes[text]();return True
            state=self.s.getmeta(f'ui-input:{uid}')
            if state=='myname' and not text.startswith('/'):
                self.v.owner_only(uid)
                if len(text.split())<2 or len(text)>120:raise RuleError('Введите имя и фамилию, до 120 символов')
                self.s.db.execute('UPDATE users SET name=? WHERE id=?',(text,uid));self.s.audit(uid,'name',{'name':text});self.s.setmeta(f'ui-input:{uid}','');self.home(uid);return True
            if state.startswith('fact|') and not text.startswith('/'):
                self.v.owner_only(uid)
                from decimal import Decimal,InvalidOperation
                try:value=Decimal(text.replace(',','.'))
                except InvalidOperation:raise RuleError('Введите число гектаров, например 1,25')
                if not value.is_finite() or value<0:raise RuleError('Гектары должны быть неотрицательным числом')
                _,day,user,order=state.split('|')
                self.s.setmeta(f'fact:{day}:{user}:{order}',str(value));self.s.audit(uid,'manual_fact',{'date':day,'user':int(user),'order':order,'hectares':str(value)});self.s.setmeta(f'ui-input:{uid}','')
                self.liveui.handle(uid,['ui','live','facts',day]);return True
            if state.startswith('register:') and not text.startswith('/'):
                if len(text.split())<2:raise RuleError('Введите имя и фамилию, например: Иван Иванов')
                self.v.register(uid,state.split(':',1)[1],text);self.s.setmeta(f'ui-input:{uid}','')
                self.send(uid,'Заявка отправлена. После подтверждения доступа нажмите «Главное меню».');return True
            if state=='stats' and not text.startswith('/'):
                from datetime import datetime
                values=text.split()
                if len(values)!=2:raise RuleError('Нужны две даты: ДД.ММ.ГГГГ ДД.ММ.ГГГГ')
                try:start,end=[datetime.strptime(v,'%d.%m.%Y').date().isoformat() for v in values]
                except ValueError:raise RuleError('Введите даты в формате ДД.ММ.ГГГГ')
                self.send(uid,self.a.flow.stats(uid,start,end));self.s.setmeta(f'ui-input:{uid}','');return True
            if not text.startswith('/'):
                self.home(uid);return True
        except RuleError as e:self.send(uid,str(e));return True
        return False
