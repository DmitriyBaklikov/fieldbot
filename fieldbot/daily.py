"""20:30 collection. Refuses to invent daily hectares from cumulative totals."""
import json,hashlib
from .labels import order_number
from datetime import datetime,time
from decimal import Decimal
from .store import now,TZ
from .payments import Payments
from .reporting import Result,comment

class Daily:
    def __init__(self,app):self.a=app;self.s=app.s;self.live=app.live
    def api_hectares(self,r,day):
        data=self.live.api.work_order(r['work_order'])['data']
        a=data['attributes'];log=(a.get('inventory_log') or {}).get('attributes',{})
        raw=log.get('raw_data') or {}
        if a.get('quantity_fact') is None or log.get('is_invalid') or not raw:return None
        if self.s.db.execute('SELECT 1 FROM transfers WHERE date=? AND clicker=?',(day,r['clicker'])).fetchone():return None
        worker=(data['relationships'].get('worker',{}).get('data') or {}).get('id')
        mapping=self.s.db.execute('SELECT worker FROM clickers WHERE serial=?',(r['clicker'],)).fetchone()
        if not mapping or mapping[0]!=worker:return None
        for row in raw.values():
            for field in ('start_at','end_at'):
                value=row.get(field)
                if not value:return None
                timestamp=datetime.fromisoformat(value.replace('Z','+00:00'))
                if timestamp.tzinfo is None or timestamp.astimezone(TZ).date().isoformat()!=day:return None
        value=Decimal(str(a['quantity_fact']))
        return value if value.is_finite() and value>=0 else None
    def collect(self,day):
        records=self.s.db.execute("SELECT r.*,u.name FROM resources r JOIN users u ON u.id=r.user_id WHERE r.date=? AND r.state='assigned'",(day,)).fetchall()
        if not records:return False
        totals={};comments={};missing=[]
        for r in records:
            value=self.s.getmeta(f'fact:{day}:{r["user_id"]}:{r["work_order"]}')
            hectares=Decimal(value) if value else self.api_hectares(r,day)
            if hectares is None:missing.append(r['work_order']);continue
            t=totals.setdefault(r['user_id'],{'name':r['name'],'hectares':Decimal(0)});t['hectares']+=hectares
            comments.setdefault(r['work_order'],[]).append(Result(r['user_id'],r['name'],hectares,None))
        if missing:
            self.s.send('daily-clarify:'+day,self.a.v.owner,'Отчёт за '+day+': требуется точная дневная разбивка по нарядам '+', '.join(order_number(self.s,o) for o in missing)+'. Откройте «План бригады» → дату → «Факт, отчёт и комментарии». Кумулятивный факт не выдан за дневной.',True)
            return False
        payments=Payments(self.s)
        money_available=True
        try:payments.refresh()
        except Exception:money_available=False
        results=[]
        old=self.s.db.execute('SELECT payload FROM reports WHERE date=?',(day,)).fetchone()
        previous={r['user']:r for r in json.loads(old[0])} if old else {}
        for user,t in totals.items():
            old_person=previous.get(user)
            # Late completion of missing money is allowed; later corrections are manual.
            if old_person:
                hectares=Decimal(old_person['hectares'])
                money=Decimal(old_person['payment']) if old_person['payment'] is not None else (payments.lookup(t['name'],day) if money_available else None)
            else:hectares=t['hectares'];money=payments.lookup(t['name'],day) if money_available else None
            results.append(Result(user,t['name'],hectares,money))
        self.a.reports.publish(day,results,manual=bool(old))
        # Do not silently publish corrections after the original daily snapshot.
        comments_ready=True
        for order,rs in comments.items():
            body=comment(day,rs)
            previous_comments=self.s.db.execute("SELECT body FROM order_comments WHERE order_id=? AND state='done'",(order,)).fetchall()
            if old and previous_comments and not any(r[0]==body for r in previous_comments):continue
            key=hashlib.sha256((day+':'+order+':'+body).encode()).hexdigest()[:12]
            prior=self.s.db.execute('SELECT state FROM order_comments WHERE key=?',(key,)).fetchone()
            if prior and prior[0]=='done':continue
            if prior and prior[0]=='uncertain':comments_ready=False;continue
            self.s.db.execute("INSERT OR IGNORE INTO order_comments VALUES(?,?,?,'uncertain')",(key,order,body))
            try:self.live.post_comment(order,body,key)
            except Exception:
                self.s.send('comment-uncertain:'+key,self.a.v.owner,'Не подтверждён комментарий к наряду '+order_number(self.s,order)+'. Нужна ручная сверка Винолога.',True);comments_ready=False;continue
            self.s.db.execute("UPDATE order_comments SET state='done' WHERE key=?",(key,))
        return comments_ready and all(r.payment is not None for r in results)
    def tick(self):
        at=now()
        dates=[r[0] for r in self.s.db.execute("SELECT DISTINCT date FROM resources WHERE state='assigned' AND date<=?",(at.date().isoformat(),))]
        for day in dates:
            if day==at.date().isoformat() and at.time().replace(tzinfo=None)<time(20,30):continue
            if self.s.getmeta('daily-done:'+day):continue
            if at.timestamp()<float(self.s.getmeta('daily-retry:'+day,'0')):continue
            self.s.setmeta('daily-retry:'+day,at.timestamp()+600)
            try:
                if self.collect(day):self.s.setmeta('daily-done:'+day,at.isoformat())
            except Exception:
                self.s.send('daily-delay:'+day,self.a.v.owner,'Отчёт за '+day+' задерживается: источник недоступен или данные неоднозначны. Повтор через 10 минут.',True)
