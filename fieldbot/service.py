from datetime import date,datetime,timedelta,time
import secrets
from .store import now,TZ

class RuleError(ValueError): pass

class Service:
    def __init__(self,store,owner): self.s,self.owner=store,owner
    def owner_only(self,actor):
        if actor != self.owner: raise RuleError('Действие доступно только владельцу')
    def user(self,uid):
        u=self.s.db.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        if not u or not u['active']: raise RuleError('Доступ ещё не подтверждён')
        return u
    def admin(self,uid):
        if uid==self.owner: return
        if self.user(uid)['role'] not in ('admin','foreman'): raise RuleError('Недостаточно прав')
    def invite(self,actor):
        self.owner_only(actor)
        code=secrets.token_urlsafe(24)
        self.s.db.execute('INSERT INTO invites(code) VALUES(?)',(code,))
        return code
    def register(self,uid,code,name):
        if not 2 <= len(name.strip()) <= 120: raise RuleError('Укажите имя и фамилию, до 120 символов')
        with self.s.transaction() as db:
            if db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise RuleError('Вы уже зарегистрированы')
            row=db.execute('SELECT * FROM invites WHERE code=?',(code,)).fetchone()
            if not row or row['used_by'] or row['revoked']: raise RuleError('Приглашение недействительно')
            db.execute('INSERT INTO users(id,name) VALUES(?,?)',(uid,name.strip()))
            db.execute('UPDATE invites SET used_by=? WHERE code=?',(uid,code))
            db.execute("INSERT INTO registration_requests VALUES(?,'pending',?)",(uid,now().isoformat()))
            self.s.send(f'register:{uid}',self.owner,f'Новая заявка на доступ\n{name}\n\nПринять сотрудника в бригаду?',reply_markup={'inline_keyboard':[[{'text':'✅ Принять','callback_data':f'ui:requestapprove:{uid}'},{'text':'Отклонить','callback_data':f'ui:requestreject:{uid}'}]]})
    def approve(self,actor,uid):
        if actor != self.owner and self.user(actor)['role']!='foreman': raise RuleError('Недостаточно прав')
        with self.s.transaction() as db:
            if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise RuleError('Пользователь не найден')
            request=db.execute('SELECT state FROM registration_requests WHERE user_id=?',(uid,)).fetchone()
            if not request or request[0] not in ('pending','approved'):raise RuleError('Заявка уже отклонена или недействительна')
            if request[0]=='approved':return
            db.execute("UPDATE registration_requests SET state='approved' WHERE user_id=?",(uid,))
            db.execute('UPDATE users SET active=1 WHERE id=?',(uid,))
            self.s.audit(actor,'approve',{'user':uid})
            self.s.send(f'approved:{uid}',uid,'Доступ открыт. Выберите действие в меню.',reply_markup={'inline_keyboard':[[{'text':'Открыть главное меню','callback_data':'ui:home'}]]})
    def reject_request(self,actor,uid):
        if actor != self.owner and self.user(actor)['role']!='foreman':raise RuleError('Недостаточно прав')
        with self.s.transaction() as db:
            request=db.execute('SELECT state FROM registration_requests WHERE user_id=?',(uid,)).fetchone()
            if not request or request[0]!='pending':raise RuleError('Заявка уже обработана')
            db.execute("UPDATE registration_requests SET state='rejected' WHERE user_id=?",(uid,))
            self.s.audit(actor,'reject_request',{'user':uid})
            self.s.send(f'rejected:{uid}',uid,'Заявка на доступ отклонена. Обратитесь к руководителю бригады.')
    def role(self,actor,uid,role):
        self.owner_only(actor)
        if role not in ('employee','admin','foreman'): raise RuleError('Роль: employee, admin или foreman')
        with self.s.transaction() as db:
            if not db.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): raise RuleError('Пользователь не найден')
            db.execute('UPDATE users SET role=? WHERE id=?',(role,uid))
            self.s.audit(actor,'role',{'user':uid,'role':role})
    def set_day(self,actor,day,working,manual=True,reason=''):
        self.owner_only(actor)
        date.fromisoformat(day)
        if day<now().date().isoformat(): raise RuleError('Прошедший день доступен только для просмотра')
        with self.s.transaction() as db:
            old=db.execute('SELECT * FROM days WHERE date=?',(day,)).fetchone()
            db.execute('INSERT INTO days(date,working,manual,reason,responsible) VALUES(?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET working=excluded.working,manual=excluded.manual,reason=excluded.reason',
                        (day,int(working),int(manual),reason,self.owner))
            if old and old['working'] and not working:
                rows=db.execute("SELECT user_id FROM bookings WHERE date=? AND status IN ('booked','confirmed','waiting')",(day,)).fetchall()
                db.execute("UPDATE bookings SET status='day_cancelled' WHERE date=? AND status IN ('booked','confirmed','waiting')",(day,))
                db.execute("UPDATE resources SET state='pending_release' WHERE date=? AND user_id IS NOT NULL",(day,))
                for r in rows: self.s.send(f'cancel:{day}:{r[0]}:{secrets.token_hex(4)}',r[0],f'{day}: работа отменена. {reason}')
            if old and not old['working'] and working:
                for u in db.execute('SELECT id FROM users WHERE active=1').fetchall():
                    self.s.send(f'reopen:{day}:{u[0]}:{secrets.token_hex(4)}',u[0],f'{day}: запись открыта. Требуется новая запись и подтверждение.')
            self.s.audit(actor,'day',{'date':day,'working':working,'manual':manual,'reason':reason})
    def weather(self,day,decision):
        old=self.s.db.execute('SELECT * FROM days WHERE date=?',(day,)).fetchone()
        self.s.audit(None,'forecast',{'date':day,'decision':repr(decision)})
        if old and old['manual']: return
        self.set_day(self.owner,day,decision.working,False,'; '.join(decision.reasons) or ('Возможен поздний выезд. Время сообщат отдельно' if decision.late else 'По прогнозу'))
    def book(self,uid,day,at=None):
        self.user(uid)
        at=(at or now()).astimezone(TZ)
        d=date.fromisoformat(day)
        if not at.date()<d<=at.date()+timedelta(days=13-at.weekday()): raise RuleError('Запись только на будущие дни текущей и следующей недели')
        late=d==at.date()+timedelta(days=1) and at.hour>=22
        with self.s.transaction() as db:
            row=db.execute('SELECT * FROM days WHERE date=?',(day,)).fetchone()
            if not row or not row['working']: raise RuleError('Запись на этот день закрыта')
            old=db.execute('SELECT status FROM bookings WHERE user_id=? AND date=?',(uid,day)).fetchone()
            if old and old[0] in ('booked','confirmed','waiting'): return old[0]
            count=db.execute("SELECT count(*) FROM bookings WHERE date=? AND status IN ('booked','confirmed')",(day,)).fetchone()[0]
            status='waiting' if count>=10 else ('confirmed' if late else 'booked')
            if late and status!='waiting':
                resource=db.execute("SELECT clicker FROM resources WHERE date=? AND state='free' AND user_id IS NULL ORDER BY clicker LIMIT 1",(day,)).fetchone()
                if not resource: raise RuleError('Нет свободной связки кликер — наряд')
                # Reservation only: external assignment is not claimed complete.
                db.execute("UPDATE resources SET state='pending_assignment',user_id=? WHERE date=? AND clicker=?",(uid,day,resource[0]))
            db.execute('INSERT INTO bookings VALUES(?,?,?,?) ON CONFLICT(user_id,date) DO UPDATE SET status=excluded.status,created=excluded.created',(uid,day,status,at.isoformat()))
            self.s.audit(uid,'book',{'date':day,'status':status})
            return status
    def confirm(self,uid,day,at=None):
        self.user(uid);at=(at or now()).astimezone(TZ)
        if date.fromisoformat(day)!=at.date()+timedelta(days=1) or at.hour>=22: raise RuleError('Срок обычного подтверждения закрыт')
        with self.s.transaction() as db:
            row=db.execute('SELECT working FROM days WHERE date=?',(day,)).fetchone()
            if not row or not row[0]: raise RuleError('День закрыт')
            changed=db.execute("UPDATE bookings SET status='confirmed' WHERE user_id=? AND date=? AND status='booked'",(uid,day)).rowcount
            if not changed: raise RuleError('Нет записи, ожидающей подтверждения')
            self.s.audit(uid,'confirm',{'date':day})
    def cancel(self,uid,day):
        self.user(uid)
        if date.fromisoformat(day)<now().date(): raise RuleError('Нельзя отменить прошедший выход')
        with self.s.transaction() as db:
            changed=db.execute("UPDATE bookings SET status='cancelled' WHERE user_id=? AND date=? AND status IN ('booked','confirmed','waiting')",(uid,day)).rowcount
            if not changed: raise RuleError('Активная запись не найдена')
            db.execute("UPDATE resources SET state='pending_release' WHERE date=? AND user_id=?",(day,uid))
            self.s.audit(uid,'cancel',{'date':day})
            for r in db.execute("SELECT user_id FROM bookings WHERE date=? AND status='waiting'",(day,)).fetchall():
                # Queue users must be allowed to compete again.
                db.execute("UPDATE bookings SET status='notified' WHERE date=? AND user_id=?",(day,r[0]))
                self.s.send(f'queue:{day}:{r[0]}:{secrets.token_hex(4)}',r[0],f'{day}: освободилось место. /book {day}')
            self.s.send(f'cancel-owner:{day}:{uid}:{secrets.token_hex(4)}',self.owner,f'{day}: сотрудник {uid} отменил выход')
    def transfer(self,actor,day,clicker,new_user,at):
        self.owner_only(actor);self.user(new_user)
        t=datetime.fromisoformat(at)
        if t.tzinfo is None: raise RuleError('Время передачи должно содержать часовой пояс')
        t=t.astimezone(TZ)
        if t.date().isoformat()!=day or t>now(): raise RuleError('Неверная дата или будущее время передачи')
        if now()>=datetime.combine(date.fromisoformat(day),time(20,30),TZ): raise RuleError('После 20:30 передачи не исправляются')
        with self.s.transaction() as db:
            r=db.execute('SELECT * FROM resources WHERE date=? AND clicker=?',(day,clicker)).fetchone()
            if not r or r['user_id'] is None: raise RuleError('Кликер не назначен')
            db.execute('INSERT INTO transfers(date,clicker,old_user,new_user,at) VALUES(?,?,?,?,?)',(day,clicker,r['user_id'],new_user,t.isoformat()))
            db.execute('UPDATE resources SET user_id=? WHERE date=? AND clicker=?',(new_user,day,clicker))
            self.s.audit(actor,'transfer',{'date':day,'clicker':clicker,'new_user':new_user,'at':t.isoformat()})
