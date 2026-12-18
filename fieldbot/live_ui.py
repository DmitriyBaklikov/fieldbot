from .labels import order_number
import json,secrets
from datetime import date
from .ui import button,pretty
from .store import now
from .service import RuleError
from .integrations import IntegrationUnavailable
from .planning import Assignment

class LiveUI:
    def __init__(self,ui):self.ui=ui;self.a=ui.a;self.s=ui.s;self.v=ui.v;self.live=self.a.live
    def send(self,uid,text,rows=None):self.ui.send(uid,text,rows)
    def overview(self,uid):
        self.v.owner_only(uid)
        n=self.s.db.execute('SELECT count(*) FROM external_orders').fetchone()[0]
        linked=self.s.db.execute('SELECT count(*) FROM clickers WHERE worker IS NOT NULL').fetchone()[0]
        self.send(uid,f'Винолог · «Кликер» №6\nНарядов инвентаризации в кеше: {n}\nНастроено кликеров: {linked}\nПоследнее чтение: {self.s.getmeta("vinolog_synced","ещё не выполнено")[:19]}\n\nНазначения отправляются только после утверждения плана владельцем.',[[button('🔄 Обновить из Винолога','ui:live:sync')],[button('📟 Настроить кликеры','ui:live:clickers')],[button('📋 Наряды','ui:live:orders:0')],[button('← Главное меню','ui:home')]])
    def clickers(self,uid):
        self.live.sync_workers(force=True)
        rows=[]
        for r in self.s.db.execute('SELECT c.serial,w.name FROM clickers c LEFT JOIN external_workers w ON w.id=c.worker ORDER BY c.serial'):
            rows.append([button(r['serial']+' · '+(r['name'] or 'выберите учётную запись'),f'ui:live:worker:{r["serial"]}:0')])
        self.send(uid,'Связь кликера и учётной записи Винолога\n\nНе выбирайте человека вместо учётной записи кликера. Список учётных записей обновляется из Винолога. Выберите логин нужного кликера, например ID@dw.ai или ID@dw.ru. Нового пользователя можно получить кнопкой обновления списка.',rows+[[button('← Винолог','ui:live:home')]])
    def orders(self,uid,page):
        rows=self.s.db.execute("SELECT id,number,status FROM external_orders ORDER BY CAST(id AS INTEGER) DESC LIMIT 10 OFFSET ?",(page*10,)).fetchall()
        keys=[[button(r['number']+' · '+r['status'],f'ui:live:order:{r["id"]}')] for r in rows]
        nav=[]
        if page:nav.append(button('← Назад',f'ui:live:orders:{page-1}'))
        if len(rows)==10:nav.append(button('Далее →',f'ui:live:orders:{page+1}'))
        if nav:keys.append(nav)
        keys.append([button('← Винолог','ui:live:home')]);self.send(uid,'Наряды из Винолога\nВыберите наряд для просмотра.',keys)
    def draft(self,uid,day):
        self.v.owner_only(uid);d=date.fromisoformat(day)
        if d<now().date():raise RuleError('Прошедший день доступен только для просмотра')
        state=self.s.db.execute('SELECT working FROM days WHERE date=?',(day,)).fetchone()
        if not state or not state[0]:raise RuleError('Сначала сделайте день рабочим')
        users=self.s.db.execute("SELECT u.id,u.name FROM bookings b JOIN users u ON u.id=b.user_id WHERE b.date=? AND b.status='confirmed' ORDER BY b.created,u.id",(day,)).fetchall()
        if not users:raise RuleError('Нет подтверждённых участников. Для теста добавьте участника в состав вручную.')
        project=json.loads(self.s.getmeta('project:'+day,'{}'));chosen={int(k):v for k,v in project.items()}
        rows=[];names={r['id']:r['name'] for r in users}
        for u in users:
            value=chosen.get(u['id'])
            rows.append([button(u['name']+' · '+(f"{value['clicker']} / {order_number(self.s,value['order'])}" if value else 'выбрать кликер и наряд'),f'ui:live:pick:{day}:{u["id"]}')])
        rows.append([button('✨ Предложить распределение автоматически',f'ui:live:auto:{day}')])
        if set(chosen)==set(names):rows.append([button('Проверить и утвердить план',f'ui:live:review:{day}')])
        rows.append([button('← Состав дня',f'ui:day:plan:{day}')])
        self.send(uid,f'Распределение · {pretty(day)}\n\nВыберите назначения участникам. Сначала предлагаются наряды выбранной учётной записи. Автоподбор сохраняет открытые наряды на кликерах; новые подбирает по общей границе клеток, а не по расстоянию между центрами. Если связность не подтверждена, бот запросит ручной выбор.',rows)
    def handle(self,uid,p):
        self.v.owner_only(uid)
        if not self.live:raise RuleError('Подключение Винолога не настроено')
        op=p[2]
        if op=='wizard':
            day=now().date().isoformat()
            state=self.s.db.execute('SELECT working FROM days WHERE date=?',(day,)).fetchone()
            count=self.s.db.execute("SELECT count(*) FROM bookings WHERE date=? AND status='confirmed'",(day,)).fetchone()[0]
            mapped=self.s.db.execute('SELECT count(*) FROM clickers WHERE worker IS NOT NULL').fetchone()[0]
            done=self.s.db.execute("SELECT count(*) FROM external_writes WHERE date=? AND state='done'",(day,)).fetchone()[0]
            report=self.s.db.execute('SELECT 1 FROM reports WHERE date=?',(day,)).fetchone()
            self.send(uid,f'Проверка цикла на сегодня · {pretty(day)}\n\n'+('✅' if state and state[0] else '⬜')+' Рабочий день\n'+('✅' if mapped else '⬜')+f' Кликеры настроены: {mapped}\n'+('✅' if count else '⬜')+f' Участников подтверждено: {count}\n'+('✅' if done else '⬜')+f' Назначений подтверждено Винологом: {done}\n'+('✅' if report else '⬜')+' Отчёт сформирован\n\nДля теста на сегодня владелец добавляет участника вручную. В обычной записи сотрудник подтверждает выход накануне. Назначения и комментарии реально изменятся на тестовом стенде только после вашего подтверждения.',[[button('1. Открыть день',f'ui:day:manage:{day}')],[button('2. Настроить кликеры','ui:live:clickers')],[button('3. Добавить участника',f'ui:live:add:{day}')],[button('4. Распределить и утвердить',f'ui:live:draft:{day}')],[button('5. Факт, отчёт и комментарии',f'ui:live:facts:{day}')],[button('Обновить шаги','ui:live:wizard')],[button('← Главное меню','ui:home')]])
        elif op=='home':self.overview(uid)
        elif op=='sync':
            self.ui.t.send(uid,'Получаю наряды и учётные записи из Винолога…')
            self.live.sync();self.overview(uid)
        elif op=='clickers':self.clickers(uid)
        elif op=='workerrefresh':
            self.live.sync_workers(force=True);self.handle(uid,['ui','live','worker',p[3],'0'])
        elif op=='worker':
            self.live.sync_workers()
            serial=p[3];page=int(p[4]);rows=self.s.db.execute("SELECT * FROM external_workers ORDER BY (email=? OR email=?) DESC,(email LIKE '%@dw.ai' OR email LIKE '%@dw.ru') DESC,name LIMIT 10 OFFSET ?",(serial+'@dw.ai',serial+'@dw.ru',page*10)).fetchall()
            buttons=[[button(r['name']+' · '+r['email'][:20],f'ui:live:map:{serial}:{r["id"]}')] for r in rows]
            nav=[]
            if page:nav.append(button('←',f'ui:live:worker:{serial}:{page-1}'))
            if len(rows)==10:nav.append(button('→',f'ui:live:worker:{serial}:{page+1}'))
            if nav:buttons.append(nav)
            buttons.append([button('🔄 Обновить учётные записи',f'ui:live:workerrefresh:{serial}')])
            buttons.append([button('← Кликеры','ui:live:clickers')]);self.send(uid,'Выберите учётную запись для кликера '+serial+'. Это влияет на назначение исполнителя в Винологе.',buttons)
        elif op=='map':
            self.send(uid,'Связать кликер '+p[3]+' с учётной записью #'+p[4]+'? Проверьте, что это тестовая учётная запись для нужного кликера.',[[button('Да, связать',f'ui:live:mapok:{p[3]}:{p[4]}')],[button('Назад','ui:live:clickers')]])
        elif op=='mapok':
            if not self.s.db.execute('SELECT 1 FROM external_workers WHERE id=?',(p[4],)).fetchone():raise RuleError('Учётная запись не найдена')
            if self.s.db.execute('SELECT 1 FROM clickers WHERE worker=? AND serial!=?',(p[4],p[3])).fetchone():raise RuleError('Эта учётная запись уже связана с другим кликером')
            self.s.db.execute('UPDATE clickers SET worker=? WHERE serial=?',(p[4],p[3]));self.s.audit(uid,'map_clicker',{'serial':p[3],'worker':p[4]});self.clickers(uid)
        elif op=='orders':self.orders(uid,int(p[3]))
        elif op=='order':
            r=self.s.db.execute('SELECT * FROM external_orders WHERE id=?',(p[3],)).fetchone()
            if not r:raise RuleError('Наряд не найден')
            data=json.loads(r['payload']);a=data['attributes'];log=a.get('inventory_log') or {};attrs=log.get('attributes',{})
            self.send(uid,f"{r['number']}\nСтатус: {r['status']}\nКлетка: {r['cell']}\nИсполнитель: {a.get('performer_name','—')}\nФактический объём наряда: {a.get('quantity_fact') if a.get('quantity_fact') is not None else 'не указан'}\nРядов в журнале: {len(attrs.get('raw_data') or {})}\n\nФакт наряда не равен выработке за выбранный день.",[[{'text':'Открыть в Винологе','url':self.live.api.base+'/vineyard/inventory_work_orders/'+r['id']}],[button('← Наряды','ui:live:orders:0')]])
        elif op=='add':
            day=p[3];users=self.s.db.execute('SELECT id,name FROM users WHERE active=1 ORDER BY name LIMIT 30').fetchall()
            self.send(uid,'Выберите участника для ручного включения в выезд. Он будет считаться подтверждённым.',[[button(r['name'],f'ui:live:addok:{day}:{r["id"]}')] for r in users]+[[button('← Состав дня',f'ui:day:plan:{day}')]])
        elif op=='addok':
            day=p[3];user=int(p[4]);self.v.user(user)
            if date.fromisoformat(day)<now().date():raise RuleError('Нельзя изменить прошедший день')
            with self.s.transaction() as db:
                state=db.execute('SELECT working FROM days WHERE date=?',(day,)).fetchone()
                if not state or not state[0]:raise RuleError('День нерабочий')
                existing=db.execute('SELECT status FROM bookings WHERE date=? AND user_id=?',(day,user)).fetchone()
                count=db.execute("SELECT count(*) FROM bookings WHERE date=? AND status IN ('booked','confirmed')",(day,)).fetchone()[0]
                if count>=10 and (not existing or existing[0] not in ('booked','confirmed')):raise RuleError('Все десять мест заняты')
                db.execute("INSERT INTO bookings VALUES(?,?,'confirmed',?) ON CONFLICT(user_id,date) DO UPDATE SET status='confirmed'",(user,day,now().isoformat()))
                self.s.audit(uid,'manual_add',{'date':day,'user':user})
            self.ui.day(uid,'plan',day)
        elif op=='facts':
            day=p[3]
            resources=self.s.db.execute("SELECT r.*,u.name FROM resources r JOIN users u ON u.id=r.user_id WHERE r.date=? AND r.state='assigned'",(day,)).fetchall()
            rows=[]
            for r in resources:
                value=self.s.getmeta(f'fact:{day}:{r["user_id"]}:{r["work_order"]}')
                rows.append([button(r['name']+' · '+order_number(self.s,r['work_order'])+' · '+(value+' га' if value else 'уточнить гектары'),f'ui:live:fact:{day}:{r["user_id"]}:{r["work_order"]}')])
            if resources and all(self.s.getmeta(f'fact:{day}:{r["user_id"]}:{r["work_order"]}') for r in resources):
                rows.append([button('Предпросмотр отчёта и комментариев',f'ui:live:reportpreview:{day}')])
            rows.append([button('← Состав дня',f'ui:day:plan:{day}')])
            self.send(uid,'Выработка · '+pretty(day)+'\n\n'+('Для каждой записи проверьте дневные гектары. Если журнал API не даёт точную разбивку, уточнение вносит владелец. Деньги читаются только из таблицы.' if resources else 'Сначала утвердите назначения и дождитесь подтверждения Винолога.'),rows)
        elif op=='fact':
            day,user,order=p[3:6]
            if not self.s.db.execute("SELECT 1 FROM resources WHERE date=? AND user_id=? AND work_order=? AND state='assigned'",(day,int(user),order)).fetchone():raise RuleError('Назначение не найдено')
            data=self.live.api.work_order(order)['data']['attributes']
            self.s.setmeta(f'ui-input:{uid}',f'fact|{day}|{user}|{order}')
            self.send(uid,f'Наряд {order_number(self.s,order)}\nФакт всего наряда в Винологе: {data.get("quantity_fact")}\n\nВведите точные гектары человека за {pretty(day)} по этому наряду, например 1,25. Факт всего наряда не подставляется как дневной автоматически.',[[button('Назад',f'ui:live:facts:{day}')]])
        elif op in ('reportpreview','reportpublish'):
            day=p[3]
            from decimal import Decimal
            from .payments import Payments
            from .reporting import Result,comment,number
            payments=Payments(self.s)
            payment_error=False
            try:payments.refresh()
            except Exception:payment_error=True
            records=self.s.db.execute("SELECT r.*,u.name FROM resources r JOIN users u ON u.id=r.user_id WHERE r.date=? AND r.state='assigned'",(day,)).fetchall()
            totals={};comments={}
            if not records:raise RuleError('Нет назначений для отчёта')
            for r in records:
                val=self.s.getmeta(f'fact:{day}:{r["user_id"]}:{r["work_order"]}')
                if not val:raise RuleError('Не все гектары уточнены')
                hectares=Decimal(val)
                t=totals.setdefault(r['user_id'],{'name':r['name'],'hectares':Decimal(0)});t['hectares']+=hectares
                comments.setdefault(r['work_order'],[]).append(Result(r['user_id'],r['name'],hectares,None))
            results=[]
            for user,t in totals.items():
                try:money=payments.lookup(t['name'],day) if not payment_error else None
                except ValueError:raise RuleError('Повтор или ошибка оплаты в таблице: требуется проверка')
                results.append(Result(user,t['name'],t['hectares'],money))
            bodies={order:comment(day,rs) for order,rs in comments.items()}
            for order,body in list(bodies.items()):
                old=self.s.db.execute("SELECT body FROM order_comments WHERE order_id=? AND state='done'",(order,)).fetchall()
                if old and not any(r[0]==body or r[0]=='Исправление. '+body for r in old):bodies[order]='Исправление. '+body
                elif old and any(r[0]=='Исправление. '+body for r in old):bodies[order]='Исправление. '+body
            if op=='reportpreview':
                text='Предпросмотр · '+pretty(day)+'\n\n'+'\n'.join(r.name+' — '+number(r.hectares)+' га; '+(number(r.payment)+' ₽' if r.payment is not None else 'оплата ожидается') for r in results)+'\n\nКомментарии к нарядам:\n'+'\n'.join(order_number(self.s,order)+': '+body for order,body in bodies.items())+'\n\nПосле подтверждения будут отправлены отчёты и дополнены комментарии выбранных нарядов на стенде. Существующий текст сохраняется.'
                self.send(uid,text[:3900],[[button('Отправить отчёты и комментарии',f'ui:live:reportpublish:{day}')],[button('← Уточнить',f'ui:live:facts:{day}')]])
            else:
                if date.fromisoformat(day)>now().date():raise RuleError('Нельзя публиковать фактический отчёт за будущую дату. Для полного теста используйте сегодняшний день.')
                self.a.reports.publish(day,results,manual=True)
                import hashlib
                errors=[];completed=0
                for order,body in bodies.items():
                    key=hashlib.sha256((day+':'+order+':'+body).encode()).hexdigest()[:12]
                    old=self.s.db.execute('SELECT state FROM order_comments WHERE key=?',(key,)).fetchone()
                    if old and old[0]=='done':completed+=1;continue
                    self.s.db.execute("INSERT INTO order_comments VALUES(?,?,?,'uncertain') ON CONFLICT(key) DO UPDATE SET state='uncertain'",(key,order,body))
                    try:self.live.post_comment(order,body,key)
                    except Exception:errors.append(order);continue
                    self.s.db.execute("UPDATE order_comments SET state='done' WHERE key=?",(key,));completed+=1
                self.s.audit(uid,'publish_results',{'date':day,'comments':completed,'unconfirmed':errors})
                text=f'Отчёты поставлены в очередь. Комментариев подтверждено: {completed}.'
                if errors:text+='\nНе подтверждены комментарии к нарядам: '+', '.join(order_number(self.s,o) for o in errors)+'. Возможны истёкшая сессия или лимит поля 720 символов; существующий текст не удаляется.'
                self.send(uid,text,[[button('← Выработка дня',f'ui:live:facts:{day}')]])
        elif op=='auto':
            self.ui.t.send(uid,'Подбираю наряды и проверяю соседство клеток по карте…')
            self.live.automatic_draft(p[3]);self.draft(uid,p[3])
        elif op=='draft':self.draft(uid,p[3])
        elif op=='pick':
            day=p[3];user=p[4]
            cs=self.s.db.execute('SELECT c.serial,w.name FROM clickers c JOIN external_workers w ON w.id=c.worker').fetchall()
            self.send(uid,'Выберите кликер участнику.',[[button(c['serial']+' · '+c['name'],f'ui:live:pickorder:{day}:{user}:{c["serial"]}:0')] for c in cs]+[[button('← Проект',f'ui:live:draft:{day}')],[button('Настроить кликеры','ui:live:clickers')]])
        elif op=='pickorder':
            day,user,serial,page=p[3],p[4],p[5],int(p[6]);c=self.s.db.execute('SELECT worker FROM clickers WHERE serial=?',(serial,)).fetchone()
            if not c or not c[0]:raise RuleError('Настройте кликер')
            rows=self.s.db.execute("SELECT id,number,cell,worker FROM external_orders WHERE status IN ('assigned_to_performer','in_progress','taken_to_work','on_pause','open') ORDER BY (worker=?) DESC,CAST(id AS INTEGER) DESC LIMIT 8 OFFSET ?",(c[0],page*8)).fetchall()
            buttons=[[button(r['number']+' · кл.'+str(r['cell'])+(' · прежний исполнитель' if r['worker']==c[0] else ''),f'ui:live:choose:{day}:{user}:{serial}:{r["id"]}')] for r in rows]
            nav=[]
            if page:nav.append(button('←',f'ui:live:pickorder:{day}:{user}:{serial}:{page-1}'))
            if len(rows)==8:nav.append(button('→',f'ui:live:pickorder:{day}:{user}:{serial}:{page+1}'))
            if nav:buttons.append(nav)
            buttons.append([button('← Проект',f'ui:live:draft:{day}')]);self.send(uid,'Выберите наряд. Назначение изменится в Винологе только после утверждения всего проекта.',buttons)
        elif op=='choose':
            day,user,serial,order=p[3:7];project=json.loads(self.s.getmeta('project:'+day,'{}'))
            if any(k!=user and (v['clicker']==serial or v['order']==order) for k,v in project.items()):raise RuleError('Кликер или наряд уже выбран другому участнику')
            project[user]={'clicker':serial,'order':order};self.s.setmeta('project:'+day,json.dumps(project));self.draft(uid,day)
        elif op=='review':
            day=p[3];project=json.loads(self.s.getmeta('project:'+day,'{}'));assignments=[Assignment(int(u),v['clicker'],v['order']) for u,v in project.items()]
            rev=self.a.flow.save_draft(uid,day,assignments)
            self.send(uid,'Утвердить план на '+pretty(day)+'?\n\n'+'\n'.join((self.s.db.execute('SELECT name FROM users WHERE id=?',(a.user,)).fetchone()[0])+f' → кликер {a.clicker} → '+order_number(self.s,a.order) for a in assignments)+'\n\nПосле нажатия бот запишет исполнителей выбранных нарядов на тестовом стенде. Существующие комментарии не изменяются.',[[button('✅ Утвердить и записать в Винолог',f'ui:live:commit:{day}:{rev}')],[button('← Исправить',f'ui:live:draft:{day}')]])
        elif op=='commit':
            self.a.flow.approve(uid,p[3],p[4]);self.a.flow.process()
            rows=self.s.db.execute('SELECT state FROM external_writes WHERE date=?',(p[3],)).fetchall()
            if rows and all(r[0]=='done' for r in rows):text='Назначения подтверждены чтением Винолога. План поставлен в очередь отправки участникам.'
            else:text='План утверждён, но не все назначения подтверждены. Проверьте состояние операций; успешные записи повторно не выполняются.'
            self.send(uid,text,[[button('Состояние операций',f'ui:live:operations:{p[3]}')],[button('← Состав дня',f'ui:day:plan:{p[3]}')]])
        elif op=='operations':
            rows=self.s.db.execute('SELECT payload,state FROM external_writes WHERE date=?',(p[3],)).fetchall()
            self.send(uid,'Состояние назначений\n'+'\n'.join(f"Наряд {order_number(self.s,json.loads(r['payload'])['order'])}: "+{'done':'записано','pending':'ожидает','uncertain':'результат неизвестен — нужна сверка','cancelled':'отменено'}.get(r['state'],r['state']) for r in rows))
        else:raise RuleError('Неизвестное действие Винолога')
