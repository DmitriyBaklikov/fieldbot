"""Exact decimal reports. No monetary values in employee messages or comments."""
from dataclasses import dataclass
from decimal import Decimal,ROUND_HALF_UP
import hashlib,json
from .store import now

@dataclass(frozen=True)
class Result:
    user:int
    name:str
    hectares:Decimal
    payment:Decimal|None
    disputed:bool=False

def number(value): return str(value.quantize(Decimal('.01'),rounding=ROUND_HALF_UP)).replace('.',',')

def comment(day,results):
    if any(r.disputed for r in results): raise ValueError('Требуется проверка авторства или разбивки')
    return day+'. '+ '; '.join(f'{r.name} — {number(r.hectares)} га' for r in results)+f'. Итого — {number(sum((r.hectares for r in results),Decimal(0)))} га.'

class Reports:
    def __init__(self,store):
        self.s=store
        store.db.execute('CREATE TABLE IF NOT EXISTS reports(date TEXT PRIMARY KEY,payload TEXT NOT NULL,version INTEGER NOT NULL)')
    def publish(self,day,results,manual=False):
        if len({r.user for r in results})!=len(results):raise ValueError('Повтор пользователя в дневном итоге')
        for r in results:
            if not r.hectares.is_finite() or r.hectares<0 or (r.payment is not None and not r.payment.is_finite()):raise ValueError('Некорректный результат')
        ordered=sorted(results,key=lambda r:r.user)
        payload=json.dumps([{'user':r.user,'name':r.name,'hectares':str(r.hectares),'payment':str(r.payment) if r.payment is not None else None,'disputed':r.disputed} for r in ordered],ensure_ascii=False,sort_keys=True)
        with self.s.transaction() as db:
            old=db.execute('SELECT * FROM reports WHERE date=?',(day,)).fetchone()
            if old and old['payload']==payload:return False
            if old and not manual:raise ValueError('Исправления выполняются только вручную')
            version=old['version']+1 if old else 1
            before={r['user']:r for r in json.loads(old['payload'])} if old else {}
            for r in ordered:
                prev=before.get(r.user)
                if prev and prev['hectares']==str(r.hectares) and prev['disputed']==r.disputed:continue
                if r.disputed:continue
                self.s.send(f'report:{day}:{version}:employee:{r.user}',r.user,f'{"Исправление. " if old else ""}{day}. {r.name} — {number(r.hectares)} га',True)
            body=f'{"Исправление. " if old else ""}Выработка команды за {day}\n'
            body+='\n'.join(f'{r.name} — {number(r.hectares)} га; '+('оплата ожидается' if r.payment is None else number(r.payment)+' ₽')+('; требуется проверка' if r.disputed else '') for r in ordered)
            body+=f'\nИтого: {number(sum((r.hectares for r in ordered),Decimal(0)))} га; известная оплата: {number(sum((r.payment for r in ordered if r.payment is not None),Decimal(0)))} ₽'
            if len(body)>4000:raise ValueError('Отчёт слишком большой: требуется разбиение')
            for uid, in db.execute("SELECT id FROM users WHERE active=1 AND role IN ('owner','admin','foreman')").fetchall():
                self.s.send(f'report:{day}:{version}:admin:{uid}',uid,body,True)
            db.execute('INSERT INTO reports VALUES(?,?,?) ON CONFLICT(date) DO UPDATE SET payload=excluded.payload,version=excluded.version',(day,payload,version))
            self.s.audit(None,'report',{'date':day,'version':version,'manual':manual})
            return True
