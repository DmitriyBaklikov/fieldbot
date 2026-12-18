from .labels import order_number
import json,secrets
from datetime import date
from .store import now
from .service import RuleError
from .planning import Assignment,validate
from .integrations import IntegrationUnavailable

class Workflows:
    def __init__(self,service,adapter=None):
        self.v=service;self.s=service.s;self.adapter=adapter
        self.s.db.executescript('''
        CREATE TABLE IF NOT EXISTS drafts(date TEXT PRIMARY KEY,revision TEXT,payload TEXT,approved INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS external_writes(key TEXT PRIMARY KEY,date TEXT,kind TEXT,payload TEXT,state TEXT DEFAULT 'pending',external_id TEXT);
        ''')
    def save_draft(self,actor,day,assignments):
        self.v.owner_only(actor);validate(assignments)
        with self.s.transaction() as db:
            if db.execute('SELECT 1 FROM external_writes WHERE date=?',(day,)).fetchone():raise RuleError('Назначения уже переданы в обработку; требуется сверка изменений')
            confirmed={r[0] for r in db.execute("SELECT user_id FROM bookings WHERE date=? AND status='confirmed'",(day,))}
            if {a.user for a in assignments}!=confirmed:raise RuleError('Состав проекта отличается от подтверждённого')
            revision=secrets.token_hex(8)
            db.execute('INSERT INTO drafts VALUES(?,?,?,0) ON CONFLICT(date) DO UPDATE SET revision=excluded.revision,payload=excluded.payload,approved=0',
                       (day,revision,json.dumps([a.__dict__ for a in assignments])))
            self.s.audit(actor,'draft',{'date':day,'revision':revision})
            return revision
    def approve(self,actor,day,revision):
        self.v.owner_only(actor)
        with self.s.transaction() as db:
            draft=db.execute('SELECT * FROM drafts WHERE date=?',(day,)).fetchone()
            if not draft or draft['revision']!=revision:raise RuleError('Проект устарел')
            if draft['approved']:return
            d=db.execute('SELECT working FROM days WHERE date=?',(day,)).fetchone()
            if not d or not d[0]:raise RuleError('День закрыт')
            assignments=[Assignment(**x) for x in json.loads(draft['payload'])];validate(assignments)
            confirmed={r[0] for r in db.execute("SELECT user_id FROM bookings WHERE date=? AND status='confirmed'",(day,))}
            if {a.user for a in assignments}!=confirmed:raise RuleError('Состав изменился: пересоздайте проект')
            for a in assignments:
                existing=db.execute('SELECT * FROM resources WHERE date=? AND (clicker=? OR work_order=?)',(day,a.clicker,a.order)).fetchall()
                if any(r['state']!='free' or r['user_id'] is not None for r in existing):raise RuleError('Ресурс уже занят или ожидает сверки')
                db.execute('DELETE FROM resources WHERE date=? AND (clicker=? OR work_order=?)',(day,a.clicker,a.order))
                db.execute("INSERT INTO resources VALUES(?,?,?,'pending_assignment',?)",(day,a.clicker,a.order,a.user))
                key=f'assign:{day}:{revision}:{a.clicker}'
                db.execute('INSERT INTO external_writes(key,date,kind,payload) VALUES(?,?,?,?)',(key,day,'assign',json.dumps(a.__dict__)))
            db.execute('UPDATE drafts SET approved=1 WHERE date=?',(day,))
            self.s.audit(actor,'approve_plan',{'date':day,'revision':revision})
    def no_show(self,actor,day,uid):
        self.v.user(actor)
        d=self.s.db.execute('SELECT * FROM days WHERE date=?',(day,)).fetchone()
        if actor!=self.v.owner and (not d or d['responsible']!=actor or self.v.user(actor)['role']!='foreman'):raise RuleError('Нет прав ответственного бригадира')
        if day!=now().date().isoformat():raise RuleError('Неявка отмечается за сегодня')
        with self.s.transaction() as db:
            if not db.execute("UPDATE bookings SET status='no_show' WHERE user_id=? AND date=? AND status='confirmed'",(uid,day)).rowcount:raise RuleError('Подтверждённый выход не найден')
            db.execute("UPDATE resources SET state='pending_release' WHERE date=? AND user_id=?",(day,uid))
            self.s.audit(actor,'no_show',{'date':day,'user':uid})
            self.s.send('no-show:'+secrets.token_hex(8),self.v.owner,f'{day}: не вышел сотрудник {uid}. Назначение ожидает снятия в Винологе.')
    def disable(self,actor,uid):
        self.v.owner_only(actor)
        if uid==self.v.owner:raise RuleError('Нельзя отключить владельца')
        # Reuse cancellation workflow so queue and resource state are updated consistently.
        days=self.s.db.execute("SELECT date FROM bookings WHERE user_id=? AND date>=? AND status IN ('booked','confirmed','waiting')",(uid,now().date().isoformat())).fetchall()
        for d in days:self.v.cancel(uid,d[0])
        with self.s.transaction() as db:
            db.execute('UPDATE users SET active=0 WHERE id=?',(uid,));db.execute("UPDATE registration_requests SET state='disabled' WHERE user_id=?",(uid,));self.s.audit(actor,'disable',{'user':uid})
    def responsible(self,actor,day,uid):
        self.v.owner_only(actor)
        if uid!=self.v.owner and self.v.user(uid)['role']!='foreman':raise RuleError('Ответственный должен быть бригадиром')
        with self.s.transaction() as db:
            if not db.execute('UPDATE days SET responsible=? WHERE date=?',(uid,day)).rowcount:raise RuleError('Дата не создана')
            self.s.audit(actor,'responsible',{'date':day,'user':uid})
    def stats(self,actor,start,end):
        self.v.admin(actor)
        date.fromisoformat(start);date.fromisoformat(end)
        if start>end:raise RuleError('Начало периода позже конца')
        from decimal import Decimal
        from .reporting import number
        totals={}
        for row in self.s.db.execute('SELECT payload FROM reports WHERE date BETWEEN ? AND ?',(start,end)):
            for r in json.loads(row[0]):
                t=totals.setdefault(r['user'],[r['name'],Decimal(0),Decimal(0),False])
                t[1]+=Decimal(r['hectares']);t[2]+=Decimal(r['payment']) if r['payment'] is not None else Decimal(0);t[3]|=r['payment'] is None or r['disputed']
        return f'{start} — {end}\n'+'\n'.join(f'{v[0]} — {number(v[1])} га; {number(v[2])} ₽'+(' (неполные/спорные данные)' if v[3] else '') for v in totals.values()) if totals else 'Отчётов за период нет.'
    def process(self):
        """Never retry an uncertain external write blindly. Reconcile before retry."""
        if self.adapter is None:return
        if hasattr(self.adapter,'release_pending'):self.adapter.release_pending()
        if hasattr(self.adapter,'enqueue_late'):self.adapter.enqueue_late()
        for row in self.s.db.execute("SELECT * FROM external_writes WHERE state='pending' ORDER BY key").fetchall():
            active=self.s.db.execute('SELECT working FROM days WHERE date=?',(row['date'],)).fetchone()
            payload=json.loads(row['payload'])
            resource=self.s.db.execute('SELECT state,user_id FROM resources WHERE date=? AND clicker=?',(row['date'],payload['clicker'])).fetchone()
            booking=self.s.db.execute('SELECT status FROM bookings WHERE date=? AND user_id=?',(row['date'],payload['user'])).fetchone()
            if not active or not active[0] or not resource or resource['state']!='pending_assignment' or resource['user_id']!=payload['user'] or not booking or booking[0]!='confirmed':
                self.s.db.execute("UPDATE external_writes SET state='cancelled' WHERE key=?",(row['key'],))
                continue
            # Persist uncertain state before leaving transaction for the external call.
            self.s.db.execute("UPDATE external_writes SET state='uncertain' WHERE key=?",(row['key'],))
            try:
                if row['kind']!='assign':raise IntegrationUnavailable('Неподдерживаемая операция')
                result=self.adapter.assign(row['date'],Assignment(**json.loads(row['payload'])),row['key'])
            except IntegrationUnavailable:
                self.s.db.execute("UPDATE external_writes SET state='pending' WHERE key=?",(row['key'],));continue
            except Exception:
                self.s.send('uncertain:'+row['key'],self.v.owner,'Исход записи в Винолог неизвестен. Требуется сверка; автоматический повтор остановлен.');continue
            with self.s.transaction() as db:
                db.execute("UPDATE external_writes SET state='done',external_id=? WHERE key=?",(str(result),row['key']))
                a=json.loads(row['payload'])
                db.execute("UPDATE resources SET state='assigned' WHERE date=? AND clicker=? AND state='pending_assignment'",(row['date'],a['clicker']))
                if row['key'].startswith('late:'):
                    self.s.send('assigned:'+row['key'],a['user'],f"{row['date']}: вам назначены кликер {a['clicker']} и наряд {order_number(self.s,a['order'])}. Назначение подтверждено Винологом.")
        for d in self.s.db.execute('SELECT * FROM drafts WHERE approved=1').fetchall():
            writes=self.s.db.execute('SELECT state FROM external_writes WHERE date=?',(d['date'],)).fetchall()
            day=self.s.db.execute('SELECT working FROM days WHERE date=?',(d['date'],)).fetchone()
            if not writes or any(r[0]!='done' for r in writes) or not day or not day[0]:continue
            assignments=json.loads(d['payload'])
            # If a cancellation raced the API, do not announce the stale plan.
            if self.s.db.execute("SELECT 1 FROM resources WHERE date=? AND state!='assigned'",(d['date'],)).fetchone():continue
            names={r['id']:r['name'] for r in self.s.db.execute('SELECT id,name FROM users')}
            body='План выезда '+d['date']+'\n'+'\n'.join(f"{names[a['user']]} — кликер {a['clicker']}, наряд {order_number(self.s,a['order'])}" for a in assignments)
            for a in assignments:self.s.send(f"plan:{d['date']}:{d['revision']}:{a['user']}",a['user'],body)
